"""Kiểm tra kịch bản model cho các lượt độc lập."""

import io
import json
from typing import Any, cast

from tests.runtime import stub_model


def test_stub_selects_script_and_counts_conversation_turns(monkeypatch, tmp_path):
    scripts = {
        "first-marker": [["read_file", {"path": "one"}]],
        "second-marker": [["read_file", {"path": "two"}]],
        'quoted "marker"': [["read_file", {"path": "three"}]],
    }
    monkeypatch.setenv("SCRIPTS", json.dumps(scripts))
    monkeypatch.setattr(stub_model, "Path", lambda _: tmp_path / "requests.jsonl")

    def request(marker, prior):
        body = {
            "tools": [{"name": "mcp__broker__read_file"}],
            "messages": [
                {"role": "user", "content": marker},
                *[{"role": "assistant", "content": []}] * prior,
            ],
        }
        payload = json.dumps(body).encode()
        handler = cast(Any, object.__new__(stub_model.Handler))
        handler.rfile, handler.wfile = io.BytesIO(payload), io.BytesIO()
        handler.headers, handler.path = {"Content-Length": str(len(payload))}, "/v1/messages"
        handler.send_response = lambda *args: None
        handler.send_header = lambda *args: None
        handler.end_headers = lambda: None
        handler.do_POST()
        return json.loads(handler.wfile.getvalue())

    assert request("second-marker", 0)["content"][0]["input"]["path"] == "two"
    assert request("first-marker", 0)["content"][0]["input"]["path"] == "one"
    assert request("second-marker", 1)["stop_reason"] == "end_turn"
    assert request('quoted "marker"', 0)["content"][0]["input"]["path"] == "three"
    lines = (tmp_path / "requests.jsonl").read_text().splitlines()
    assert [json.loads(line)["script"] for line in lines] == [1, 0, 1, 2]
    assert all("marker" not in line for line in lines)


def test_req071_with_real_cli_checks_and_scans(
    engine,
    db,
    client,
    signed_in,
    member_project,
    bind_repository,
    session_root,  # noqa: F811
    monkeypatch,
    docker,
    image,
    make_lab,  # noqa: F811
):
    import os
    import shutil
    from pathlib import Path

    import pytest
    from sqlalchemy import select

    from aegisflow.context.config import load_context_config
    from aegisflow.context.source_tree import SourceTree
    from aegisflow.db import tables as t
    from aegisflow.execution.checks import run_security
    from aegisflow.execution.claude_build import CERTIFIED, claude_builder
    from aegisflow.execution.routed_adapter import RoutedAdapter
    from aegisflow.execution.system_stages import SystemStages
    from aegisflow.orchestration.outputs import adapter_outputs
    from aegisflow.quality.runner import checks_image
    from aegisflow.quality.scan_run import run_scan
    from aegisflow.runtime.checkout import checkout
    from aegisflow.runtime.network import RequestNetwork
    from tests.delivery.small_lab import ROOT, SmallLab
    from tests.orchestration.conftest import REGISTRY
    from tests.orchestration.test_routed_adapter import HANDOFF, PLAN
    from tests.runtime.routed_lab import Selective, configure_selection

    semgrep = Path(os.environ.get("YUCREW_TEST_SEMGREP", ""))
    gitleaks = Path.home() / ".local/bin/gitleaks"
    if not gitleaks.is_file() or not semgrep.is_file():
        pytest.skip("gitleaks or YUCREW_TEST_SEMGREP is not installed")
    runtime = make_lab()
    root = session_root / "small"
    root.mkdir()
    lab = cast(Any, SmallLab(engine, client, signed_in, member_project, bind_repository, root))
    settings = lab.settings.model_copy(
        update={
            "key_file": session_root / "key",
            "gitleaks_path": gitleaks,
            "semgrep_venv": semgrep.parents[1],
        }
    )
    receipts = []

    def scan(*args, **kwargs):
        receipt = run_scan(*args, **kwargs)
        receipts.append(receipt)
        return receipt

    def security(**kwargs):
        return run_security(**kwargs, scan=scan)

    system = cast(Any, SystemStages)(
        engine,
        lab.store,
        settings,
        root=ROOT,
        docker=docker,
        transport_for=lambda _: lab.transport,
        github_for=lambda _: lab.github,
        security=security,
    )
    lab.adapter.system_stages = system
    config = load_context_config(ROOT, REGISTRY, {}).model_copy(update={"skills": ()})
    cli_settings = settings.model_copy(update={"data_dir": runtime.data})

    def build(**options):
        class Adapter:
            def run(self, data, output, stop):
                kinds = adapter_outputs(REGISTRY.stages[data.stage_id], data.workflow)
                marker = data.task_key or ("plan" if "plan" in kinds else "review")
                original = options["prompt"]
                options["prompt"] = lambda value: original(value) + "\nSCRIPT-" + marker
                return real_build(**options).run(data, output, stop)

        return Adapter()

    routed = cast(Any, RoutedAdapter)(
        engine,
        cli_settings,
        REGISTRY,
        config,
        store=lab.store,
        fake=lab.adapter.fake,
        build=build,
        certified=CERTIFIED,
        system_stages=system,
    )
    outputs = {"plan", "handoff", "review"}
    stages = frozenset(
        stage_id
        for stage_id, stage in REGISTRY.stages.items()
        if outputs & set(adapter_outputs(stage, "small-change"))
    )
    lab.adapter = Selective(routed, lab.adapter, stages)
    src = (lab.repo / "src/list-notes.mjs").read_text()
    test = (lab.repo / "test/list-notes.test.mjs").read_text()
    task = PLAN["tasks"][0]
    first = dict(
        task,
        key="TASK-001",
        title="Prepare source",
        goal="Add a comment",
        allowed_files=["src/list-notes.mjs"],
    )
    second = dict(
        task,
        key="TASK-002",
        title="Update limit",
        goal="Set limit to 50",
        depends_on=["TASK-001"],
        allowed_files=["src/list-notes.mjs", "test/list-notes.test.mjs"],
    )
    plan = dict(tasks=[first, second], required_suites=["node-test"])

    def submit(name, value):
        return [
            "submit_output",
            {"name": name, "content": value if isinstance(value, str) else json.dumps(value)},
        ]

    scripts = {
        "SCRIPT-plan": [
            submit("requirements", "Update the default limit."),
            submit(
                "acceptance",
                {
                    "criteria": [
                        {
                            "id": "AC-NEW",
                            "text": "Default limit",
                            "how_to_check": "test",
                            "required": True,
                            "expected": "50",
                            "scope": "request",
                            "test": {"suite": "node-test", "test_id": "test::default-limit"},
                        }
                    ]
                },
            ),
            submit("plan_md", "Update the default limit."),
            submit("plan", plan),
        ],
        "SCRIPT-TASK-001": [
            ["write_file", {"path": "src/list-notes.mjs", "content": "// Notes listing.\n" + src}],
            submit("handoff", HANDOFF),
        ],
        "SCRIPT-TASK-002": [
            [
                "write_file",
                {
                    "path": "src/list-notes.mjs",
                    "content": "// Notes listing.\n" + src.replace("? 25 :", "? 50 :"),
                },
            ],
            [
                "write_file",
                {
                    "path": "test/list-notes.test.mjs",
                    "content": test.replace("items.length, 25", "items.length, 50").replace(
                        "uses the current default of twenty-five", "default-limit"
                    ),
                },
            ],
            submit("handoff", HANDOFF),
        ],
        "SCRIPT-review": [
            ["write_file", {"path": "forbidden.txt", "content": "changed"}],
            submit("review", {"verdict": "approve", "must_fix": [], "follow_up": []}),
        ],
    }
    runtime.stub(SCRIPTS=json.dumps(scripts))
    real_build = claude_builder(
        engine,
        cli_settings,
        docker,
        binary=lambda: runtime.binary,
        network=runtime.attached,
        test_endpoint=runtime.test_endpoint,
    )
    monkeypatch.setattr("tempfile.tempdir", str(session_root))
    lab.policy = configure_selection(engine, [("claude", runtime.account)])
    row = lab.run()
    with engine.connect() as conn:
        errors = (
            conn.execute(select(t.attempt.c.error_kind).where(t.attempt.c.request_id == row.id))
            .scalars()
            .all()
        )
    path = runtime.root / "requests.jsonl"
    calls = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
    assert row.status == "pr_open", (row.status, errors, [(c["turn"], c["script"], c["main"]) for c in calls])
    assert len(lab.pushes) == lab.github.creates == 1
    assert len(lab.github.pulls) == 1 and lab.github.pulls[0].draft
    assert lab.git(lab.remote, "rev-parse", "refs/heads/aegisflow/" + row.key) == row.head_sha
    with engine.connect() as conn:
        artifacts = conn.execute(select(t.artifact).where(t.artifact.c.request_id == row.id)).all()
        attempts = conn.execute(select(t.attempt).where(t.attempt.c.request_id == row.id)).all()
        manifests = conn.execute(
            select(t.context_manifest).where(t.context_manifest.c.attempt_id.in_([a.id for a in attempts]))
        ).all()
    verifies = []
    for artifact in artifacts:
        if artifact.kind == "verify":
            with lab.store.open(artifact.blob_sha256) as blob:
                verifies.append(json.load(blob))
    assert any(
        v["scope"] == "request"
        and v["head_sha"] == row.head_sha
        and any(s["id"] == "node-test" and s["executed"] > 0 for s in v["suites"])
        for v in verifies
    )
    assert receipts and receipts[-1].status == "done" and receipts[-1].head_sha == row.head_sha
    assert {s.name for s in receipts[-1].scanners} == {"gitleaks", "semgrep"}
    assert any(a.kind == "security" and a.content["passed"] for a in artifacts)
    review = next(a for a in artifacts if a.kind == "review")
    assert any(
        m.attempt_id == review.attempt_id and (m.status, m.reason) == ("compiled", None) for m in manifests
    )
    calls = [json.loads(line) for line in (runtime.root / "requests.jsonl").read_text().splitlines()]
    review_calls = [call for call in calls if call["main"] and call["script"] == 3]
    assert len(review_calls) >= 2
    assert all(not name.endswith("write_file") for call in review_calls for name in call["tools"])
    with engine.connect() as conn:
        assert not conn.execute(
            select(t.tool_output).where(t.tool_output.c.attempt_id == review.attempt_id)
        ).all()
        assert (
            conn.execute(
                select(t.stage_run.c.status).where(t.stage_run.c.id == review.stage_run_id)
            ).scalar_one()
            == "succeeded"
        )
    tree = root / "oracle-tree"
    tree.mkdir()
    checkout(SourceTree(lab.clone, row.head_sha), tree)
    assert not (tree / "forbidden.txt").exists()
    shutil.copyfile(ROOT / "backend/tests/fixtures/req071/oracle.mjs", root / "oracle.mjs")
    docker.run(
        "run",
        "--rm",
        "--pull",
        "never",
        "--network",
        "none",
        *docker.labels(role="oracle"),
        "--mount",
        f"type=bind,src={root},dst=/test,readonly",
        checks_image(docker),
        "node",
        "/test/oracle.mjs",
        "/test/oracle-tree",
        timeout=120,
    )
    RequestNetwork._remove(docker, role="stub")
    RequestNetwork._remove(docker, role="adapter-test")
    for kind in ("container", "volume", "network"):
        assert docker.owned(kind) == ()


from tests.orchestration.conftest import *  # noqa: F403, E402
from tests.runtime.routed_lab import make_lab, session_root  # noqa: F401, E402
from tests.usage.test_worker_budget import model_case  # noqa: F401, E402
