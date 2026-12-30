"""Đánh giá từ đầu đến cuối: lệnh thật, API thật, database thật; không chèn kết quả bằng tay."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
from datetime import UTC, datetime

import pytest
import yaml
from sqlalchemy import select

from aegisflow.admin.runtime import certify, set_enabled
from aegisflow.api.blobs import BlobStore
from aegisflow.context import agent_versions as av
from aegisflow.contracts.base import canonical_json
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.evaluation import import_command, subject
from aegisflow.evaluation.cases import load_cases
from aegisflow.execution.fake_adapter import FakeAdapter
from aegisflow.orchestration.execute import run_stage
from aegisflow.orchestration.policy import EnginePolicy
from aegisflow.orchestration.relay import relay
from aegisflow.runtime.conformance import CASE_IDS
from aegisflow.settings import Settings
from tests.api.test_fake_planning import create_and_drain
from tests.evaluation import support as s
from tests.orchestration.conftest import REGISTRY

API = "/api/v1/evaluations"
PARTS = (
    "config",
    "prompts",
    "workflows",
    "scripts",
    "backend/aegisflow/context",
    "backend/aegisflow/knowledge",
)


class Lab:
    """Một bản cài: lệnh nhập đọc env, API đọc app.state như sau khi khởi động lại."""

    def __init__(self, tmp_path, monkeypatch, app, client, signed_in, database_url):
        self.tmp, self.patch, self.app = tmp_path, monkeypatch, app
        self.client, self.signed_in = client, signed_in
        self.corpus = s.corpus(tmp_path)
        monkeypatch.setenv("YUCREW_DATABASE_URL", database_url)
        monkeypatch.setenv("YUCREW_DATA_DIR", str(tmp_path / "data"))
        s.use(app, self.corpus, None)

    def build(self, name, prompt_line=None):
        """Bản sao tạm của cấu hình; `prompt_line` sửa đúng một file prompt."""
        root = self.tmp / f"install-{name}"
        for part in PARTS:
            shutil.copytree(s.ROOT / part, root / part, ignore=shutil.ignore_patterns("__pycache__"))
        if prompt_line:
            with (root / "prompts/stages/plan.md").open("a") as prompt:
                prompt.write(f"\n{prompt_line}\n")
        return root

    def install(self, root):
        self.patch.setattr(subject, "PRODUCT_ROOT", root)
        settings = Settings.from_env(os.environ)
        installed = subject.load_installed(settings)
        bundle = av.installed_bundle(root, settings)
        assert bundle.version == installed.version
        with self.app.state.engine.begin() as conn:
            av.save(conn, bundle, "installed", bundle.version)
        self.app.state.agent_bundle = bundle
        self.app.state.subject = installed
        return installed

    def command(self, *args):
        self.patch.setattr(sys, "argv", ["import_command", "--root", str(self.corpus), *args])
        assert import_command.main() == 0

    def certify(self, *, version="2.1.332", image=s.IMAGE):
        report = {
            "status": "certified",
            "profile": {
                "id": "claude-linux",
                "cli": "claude",
                "version": version,
                "os": "linux",
                "backend": "docker",
                "binary_sha256": "a" * 64,
            },
            "cases": [{"id": case, "status": "pass"} for case in CASE_IDS],
            "environment": {"sandbox_image": image},
        }
        report["digest"] = hashlib.sha256(canonical_json(report)).hexdigest()
        path = self.tmp / "report.json"
        path.write_text(json.dumps(report))
        certify(self.app.state.engine, path)
        set_enabled(self.app.state.engine, "claude-linux", enabled=True, accept_terms=True)

    def facts(self, junit, *, commit=s.COMMIT, when=None):
        """Lệnh nhập đọc JUnit thành biên nhận của commit này."""
        approval = {"approved": True, "by": "owner", "when": s.NOW.isoformat()}
        data = {
            "current": {
                "profile": "linux",
                "commit": commit,
                "image_digest": s.IMAGE,
                "clis": {"claude": "2.1.332"},
            },
            "receipts": [
                {
                    "junit": junit,
                    "suite": "pytest",
                    "profile": "linux",
                    "commit": commit,
                    "cli": "claude",
                    "cli_version": "2.1.332",
                    "image_digest": s.IMAGE,
                    "os": "linux",
                    "evidence": "simulated",
                    "when": (when or datetime.now(UTC)).isoformat(),
                }
            ],
            "dependencies": {"K12": True},
            "capabilities": {"preview": approval},
        }
        (self.tmp / "facts.json").write_text(json.dumps(data))
        self.command("--facts", str(self.tmp / "facts.json"))

    def send(self, action, who, *, unevaluated=False):
        """Chỉ Agent Registry đổi được phiên bản đang dùng: bản đang cài, hoặc quay lại bản đã dùng."""
        revision = self.client.get(f"{API}/version").json()["revision"]
        headers = self.signed_in | {
            "Idempotency-Key": f"{action}-{revision}-{who.version[:8]}",
            "If-Match": etag_of("evaluation-version:global", revision),
        }
        extra = {"version": who.version} if action == "rollback" else {"confirmUnevaluated": unevaluated}
        body = {"reason": "go", "pointerRevision": revision, **extra}
        return self.client.post(f"/api/v1/agent-registry/{action}", json=body, headers=headers)


@pytest.fixture
def lab(tmp_path, monkeypatch, app, client, signed_in, database_url):
    return Lab(tmp_path, monkeypatch, app, client, signed_in, database_url)


def test_cheaper_prompt_version_with_an_old_head_is_blocked_and_cannot_be_used(
    lab, engine, client, signed_in, member_project, bind_repository
):
    store = BlobStore(lab.tmp / "data")
    project = member_project("versions")
    bind_repository(project)
    shipped, a, b = (
        lab.build("shipped"),
        lab.build("a", "Trả kế hoạch ngắn."),
        lab.build("b", "Bỏ phần giải thích."),
    )
    cases = [c for c in load_cases(lab.corpus).cases if c.case.split == "train" and c.case.workflow is None]
    stale_case, clean_case = cases[0], cases[1]

    def evaluate(root, tokens, stale=None):
        """Ca hợp đồng chạy thật, một lượt mô phỏng thật, rồi kết quả chấm của hai ca."""
        who = lab.install(root)
        lab.command("--contract")
        # Một stage chạy thật trên engine với đúng version đang chọn, để kết quả chỉ về attempt có thật.
        request = create_and_drain(client, signed_in, engine, store, project, drain=False)
        attempt = run_next(engine, store, request.id, who.version)
        origin = {"project_id": project, "request_id": request.id, "attempt_id": attempt}
        runs = []
        for case in cases[:2]:
            stale_here = case == stale
            item = s.scored(case, who, tokens=tokens, stale=stale_here, when=datetime.now(UTC), origin=origin)
            item["run"]["attempt"] = attempt
            for evidence in item["evidence"]:
                evidence["attempt"] = attempt
            runs.append(item)
        path = lab.tmp / "results.json"
        path.write_text(json.dumps({"runs": runs}))
        lab.command("--results", str(path))
        return who

    version_a = evaluate(a, 1000)
    version_b = evaluate(b, 600, stale=stale_case)
    # Mỗi request giữ bản cài đã ghim; kích hoạt chỉ đổi request tạo sau.
    lab.certify()
    body = "".join(f'<testcase classname="test_a" name="{code}"/>' for code in s.CODES)
    (lab.tmp / "junit.xml").write_text(f"<testsuite>{body}</testsuite>")
    lab.facts("junit.xml")
    first = lab.install(shipped)
    assert lab.send("use-installed", first, unevaluated=True).status_code == 200

    assert len({first.version, version_a.version, version_b.version}) == 3
    assert version_a.prompts != version_b.prompts and version_a.skills == version_b.skills

    view = client.get(f"{API}/compare", params={"left": version_a.version, "right": version_b.version}).json()
    compared = {item["id"]: item for item in view["simulated"]}
    stale, clean = compared[stale_case.case.id], compared[clean_case.case.id]
    assert stale["right"]["verdict"] == "blocked"
    assert stale["right"]["blockingFacts"] == ["stale_head"]
    assert stale["right"]["lower"]["value"] == 98
    assert stale["tokenDifference"]["value"] == -400
    assert (stale["better"], stale["exclusionReasons"]) == (False, ["right:blocked"])
    assert clean["better"] is True

    lab.install(a)
    assert lab.send("use-installed", version_a).status_code == 200
    lab.install(b)
    refused = lab.send("use-installed", version_b)
    assert (refused.status_code, refused.json()["code"]) == (409, "evaluation_failed")
    assert client.get(f"{API}/version").json()["active"]["version"] == version_a.version
    assert lab.send("rollback", first).status_code == 200
    assert client.get(f"{API}/version").json()["active"]["version"] == first.version
    lab.install(a)
    assert lab.send("use-installed", version_a).status_code == 200

    request = create_and_drain(client, signed_in, engine, store, project, drain=False)
    assert run_next(engine, store, request.id, version_b.version) == "version_not_loaded"
    with engine.connect() as conn:
        run = conn.execute(select(t.stage_run).where(t.stage_run.c.request_id == request.id)).one()
        assert run.status == "queued"
    attempt = run_next(engine, store, request.id, version_a.version)
    with engine.connect() as conn:
        pinned = conn.scalar(select(t.attempt.c.subject_version).where(t.attempt.c.id == attempt))
    assert pinned == version_a.version


def run_next(engine, store, request_id, version):
    """Worker nạp `version` chạy stage đang chờ của request; trả ID attempt hoặc lý do không nhận."""
    relay(engine, REGISTRY)
    with engine.connect() as conn:
        run = conn.execute(
            select(t.stage_run).where(
                t.stage_run.c.request_id == request_id, t.stage_run.c.status == "queued"
            )
        ).one()
    outcome = run_stage(
        engine,
        store,
        FakeAdapter(REGISTRY),
        REGISTRY,
        EnginePolicy(subject_version=version),
        run.project_id,
        run.id,
        "worker",
    )
    if outcome != "accepted":
        return outcome
    with engine.connect() as conn:
        return conn.scalar(select(t.attempt.c.id).where(t.attempt.c.stage_run_id == run.id))


# Hai mã của bảng thử trỏ vào test thật không cần database; mã khác trỏ vào test không chạy.
REAL = {
    "P0-2": "backend/tests/registry/test_registry.py::test_required_safety_stages",
    "P0-4": "backend/tests/quality/test_seal.py::test_each_reason",
}
SKIP_PLUGIN = """import os, pytest

def pytest_collection_modifyitems(items):
    for item in items:
        if item.originalname == os.environ.get("SKIP_TEST"):
            item.add_marker(pytest.mark.skip(reason="skipped on purpose"))
"""


def junit(tmp, name, skip=""):
    """Chạy đúng lệnh tài liệu hướng dẫn: --rootdir=. để ID trong JUnit khớp bảng phát hành."""
    (tmp / "skip_one.py").write_text(SKIP_PLUGIN)
    options = ["--rootdir=.", "-q", "-p", "no:cacheprovider", "-p", "skip_one"]
    done = subprocess.run(
        [sys.executable, "-m", "pytest", *options, *REAL.values(), f"--junitxml={tmp / name}"],
        cwd=s.ROOT,
        env=os.environ | {"PYTHONPATH": str(tmp), "SKIP_TEST": skip},
        capture_output=True,
        timeout=300,
    )
    assert done.returncode == 0, f"pytest_exit_{done.returncode}"
    return name


def test_receipts_from_a_real_pytest_run_count_only_for_the_same_commit_cli_and_image(lab, client, app):
    matrix = lab.corpus / "evals/release/matrix.yaml"
    data = yaml.safe_load(matrix.read_text())
    for entry in data["entries"]:
        if entry["code"] in REAL:
            entry["claims"][0]["tests"] = [{"suite": "pytest", "id": REAL[entry["code"]]}]
    matrix.write_text(yaml.safe_dump(data))
    lab.certify()

    def codes():
        view = client.get(f"{API}/release").json()
        return {c["code"]: (c["state"], c["tests"][0]["reason"]) for c in view["evidence"]}

    lab.facts(junit(lab.tmp, "all.xml"))
    assert [codes()[code] for code in REAL] == [("met", None)] * 2
    assert codes()["P0-1"] == ("not_measured", "missing")
    # Cùng tên test trong bảng phát hành thật cũng được tính.
    app.state.evals_root = s.ROOT
    view = client.get(f"{API}/release").json()
    real = {x["id"]: x["state"] for code in view["evidence"] for x in code["tests"]}
    assert [real[name] for name in REAL.values()] == ["met"] * 2
    app.state.evals_root = lab.corpus

    s.use(app, lab.corpus, None, commit="e" * 40)
    assert [codes()[code] for code in REAL] == [("not_met", "other_commit")] * 2
    s.use(app, lab.corpus, None)
    lab.certify(version="2.1.319")
    assert [codes()[code] for code in REAL] == [("not_met", "other_cli")] * 2
    lab.certify(image="sha256:" + "f" * 64)
    assert [codes()[code] for code in REAL] == [("not_met", "other_image")] * 2
    lab.certify()
    assert [codes()[code] for code in REAL] == [("met", None)] * 2

    lab.facts(junit(lab.tmp, "skipped.xml", skip="test_each_reason"))
    assert codes()["P0-4"] == ("not_met", "skipped")
    assert codes()["P0-2"] == ("met", None)
