"""Thành phần dùng chung cho thử nghiệm adapter thật."""

import os
import re
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import func, insert, select

from aegisflow.admin.runtime import add_account
from aegisflow.api.blobs import BlobStore
from aegisflow.context.config import load_context_config
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.execution.claude_build import CERTIFIED, claude_builder, cli_builder
from aegisflow.execution.fake_adapter import FakeAdapter
from aegisflow.execution.routed_adapter import RoutedAdapter
from aegisflow.orchestration.outputs import adapter_outputs
from aegisflow.orchestration.policy import EnginePolicy
from aegisflow.runtime.cli_adapter import CliAdapter
from aegisflow.runtime.codex_driver import find_codex_binary
from aegisflow.runtime.driver import driver_for
from aegisflow.runtime.network import NetworkPool
from aegisflow.runtime.profiles import BinaryIdentity, binary_digest
from aegisflow.runtime.tree import export_tree, import_tree
from aegisflow.settings import Settings
from tests.api.test_fake_planning import create_and_drain
from tests.orchestration.conftest import run_jobs
from tests.usage.test_worker_budget import REGISTRY, execute

from .test_controller import real_binary, session_root, start_stub  # noqa: F401


class Selective:
    def __init__(self, routed, fake, stage_ids):
        self.routed, self.fake, self.stage_ids = routed, fake, stage_ids

    def run(self, stage_input, output_dir, stop):
        adapter = self.routed if stage_input.stage_id in self.stage_ids else self.fake
        return adapter.run(stage_input, output_dir, stop)


@pytest.fixture
def make_lab(engine, model_case, docker, image, session_root):  # noqa: F811
    def make(name="a", text="hello", *, cli="claude", account_id=None, network_name=None):
        return build_lab(cli, name, text, account_id, network_name)

    def build_lab(cli, name, text, account_id, network_name):
        top = session_root
        if cli == "codex":
            source = os.environ.get("YUCREW_CONFORMANCE_CLI") or shutil.which("codex")
            if source is None:
                pytest.skip("Không có binary Codex")
            native = find_codex_binary(Path(source))
            version_text = subprocess.run(
                [str(native), "--version"], capture_output=True, text=True, timeout=10, check=True
            ).stdout
            match = re.fullmatch(r"codex-cli\s+(\d+\.\d+\.\d+)\s*", version_text)
            if match is None:
                pytest.skip("Cần Codex CLI")
            version = match.group(1)
            binary_path = top / ("codex-" + name)
            shutil.copyfile(native, binary_path)
            binary_path.chmod(0o700)
            binary = BinaryIdentity(
                path=str(binary_path),
                sha256=binary_digest(binary_path),
                version=version,
            )
        else:
            binary = real_binary(top)
            version = subprocess.run(
                [binary.path, "--version"], capture_output=True, text=True, check=True
            ).stdout
            match = re.match(r"\d+\.\d+\.\d+", version)
            assert match
            binary = binary.model_copy(update={"version": match.group()})
        key = top / "key"
        key.write_text("k")
        profile_id, provider = ("codex-linux", "openai") if cli == "codex" else ("claude-linux", "anthropic")
        with engine.begin() as conn:
            values = dict(
                id=profile_id,
                cli=cli,
                cli_version=binary.version,
                os="linux",
                backend="docker",
                binary_sha256=binary.sha256,
                status="enabled",
                report={},
                report_digest="d",
                certified_at=datetime.now(UTC),
                enabled_at=datetime(2020, 1, 1, tzinfo=UTC),
            )
            changed = conn.execute(
                t.runtime_profile.update().where(t.runtime_profile.c.id == profile_id).values(**values)
            )
            if not changed.rowcount:
                conn.execute(insert(t.runtime_profile).values(**values))
        data = top / "d"
        data.mkdir(exist_ok=True)

        root = top / name
        root.mkdir()
        account = account_id or add_account(engine, data, provider, "Fake", lambda: "fake-" + uuid4().hex)
        network = network_name or "adapter-" + uuid4().hex
        if network_name is None:
            NetworkPool().create(docker, network, internal=True, labels={"role": "adapter-test"})
        with engine.begin() as conn:
            conn.execute(
                t.runtime_account.update()
                .where(t.runtime_account.c.id == account)
                .values(kind="api_key" if cli == "claude" else None)
            )
        source = root / "source"
        source.mkdir()
        (source / "input.txt").write_text(text)
        case = model_case()
        seen = SimpleNamespace(content=None, attempts=[], result=None)

        @contextmanager
        def attached(_):
            yield SimpleNamespace(proxy_url="http://127.0.0.1:9", internal=network)

        def workspace(stage, grant):
            seen.attempts.append(stage.attempt_id)
            return import_tree(docker, source, grant)

        def collect(stage, snapshot, output, box):
            exported = root / "exported"
            exported.mkdir()
            export_tree(docker, snapshot, exported, max_bytes=10**6, max_files=10)
            seen.box = box
            seen.content = (exported / "input.txt").read_text()
            FakeAdapter(REGISTRY).run(stage, output, lambda: False)

        from aegisflow.runtime.controller import TestEndpoint
        from aegisflow.runtime.provider_egress import Trust

        options = dict(
            engine=engine,
            docker=docker,
            settings=Settings(database_url="postgresql://unused", data_dir=data, key_file=key),
            profile_id=profile_id,
            account_id=account,
            binary=lambda: binary,
            prompt=lambda _: "Read input.txt",
            workspace=workspace,
            collect=collect,
            model="claude-sonnet-4-6",
            commands=None,
            rebind=lambda _: pytest.fail("unexpected_rebind"),
            allow_write=False,
            network=attached,
            test_endpoint=TestEndpoint(origin="http://model:8080", trust=Trust(), network=network),
        )

        class Lab:
            def __init__(self):
                self.root, self.data, self.account, self.case, self.seen = root, data, account, case, seen
                self.binary, self.attached, self.network_name = binary, attached, network

            def stub(self, **env):
                script_name = "stub_responses.py" if cli == "codex" else "stub_model.py"
                identifier = start_stub(docker, image, root, network, script_name=script_name, **env)
                from .test_controller import endpoint_for

                key_file = data / "runtime/accounts" / account / "token"
                if key_file.exists():
                    (root / "expected-key").write_bytes(key_file.read_bytes())
                    options["test_endpoint"] = endpoint_for(docker, root, network)
                else:
                    options["test_endpoint"] = TestEndpoint(
                        origin="http://model:8080", trust=Trust(), network=network
                    )
                self.test_endpoint = options["test_endpoint"]
                return identifier

            def run(self, stop=None, execution_policy=None, **changes):
                adapter = CliAdapter(driver=driver_for(cli), **{**options, **changes})

                class Recorded:
                    def run(self, stage_input, output_dir, stop):
                        seen.result = adapter.run(stage_input, output_dir, stop)
                        return seen.result

                if execution_policy is not None:
                    from aegisflow.orchestration.execute import run_stage

                    return run_stage(
                        engine,
                        case[3],
                        Recorded(),
                        REGISTRY,
                        execution_policy,
                        case[0],
                        case[2].id,
                        "worker",
                        stop=stop,
                    )
                return execute(engine, case, Recorded(), stop=stop)

            def run_and_die(self):
                engine.dispose(close=False)
                self.run()

            def runtime(self):
                with engine.connect() as conn:
                    return (
                        conn.execute(
                            select(t.runtime_attempt).where(t.runtime_attempt.c.project_id == case[0])
                        )
                        .mappings()
                        .all()
                    )

            def request(self):
                with engine.connect() as conn:
                    return conn.execute(select(t.request).where(t.request.c.id == case[1])).one()

            def leftovers(self):
                return [
                    item
                    for attempt in seen.attempts
                    for kind in ("container", "volume", "network")
                    for item in docker.owned(kind, attempt=attempt)
                ]

        return Lab()

    return make


def selection_policy():
    models = (("claude", "claude-sonnet-4-6"), ("codex", "gpt-5.2-codex"))
    return EnginePolicy(
        select_accounts=True,
        model_defaults=tuple((cli, tier, model) for cli, model in models for tier in ("cheap", "strong")),
    )


def configure_selection(engine, accounts):
    policy = selection_policy()
    with engine.begin() as conn:
        for cli, account in accounts:
            model = next(model for name, _, model in policy.model_defaults if name == cli)
            conn.execute(
                insert(t.runtime_account_model).values(
                    allowed=True,
                    account_id=account,
                    model=model,
                    status="available",
                    source="fake",
                    checked_at=func.clock_timestamp(),
                )
            )
    return policy


def drive(client, signed_in, engine, store, project, until, adapter, on_created=None, on_job_done=None):
    """Chạy và duyệt cổng đến lượt cần kiểm tra."""
    request = create_and_drain(client, signed_in, engine, store, project, drain=False)
    if on_created is not None:
        on_created()
    for _ in range(5):
        run_jobs(engine, store, adapter, policy=selection_policy(), on_job_done=on_job_done)
        with engine.connect() as conn:
            runs = conn.execute(
                select(t.stage_run).where(t.stage_run.c.request_id == request.id).order_by(t.stage_run.c.seq)
            ).all()
            matched = next((row for row in runs if until(row)), None)
            if matched is not None:
                return request, matched
            gate = conn.execute(
                select(t.gate)
                .join(
                    t.stage_run,
                    (t.stage_run.c.project_id == t.gate.c.project_id)
                    & (t.stage_run.c.id == t.gate.c.gate_run_id),
                )
                .where(
                    t.gate.c.project_id == project,
                    t.gate.c.request_id == request.id,
                    t.gate.c.closed_at.is_(None),
                    t.stage_run.c.status == "waiting_approval",
                )
            ).first()
        assert gate is not None
        response = client.post(
            f"/api/v1/projects/{project}/requests/{request.id}/approvals",
            json={
                "gateRunId": gate.gate_run_id,
                "gate": gate.kind,
                "revision": gate.revision,
                "digest": gate.digest,
                "decision": "approve",
            },
            headers=signed_in
            | {"Idempotency-Key": uuid4().hex, "If-Match": etag_of(gate.gate_run_id, gate.revision)},
        )
        assert response.status_code == 200
    raise AssertionError("run_not_reached")


def prepare_routed(
    member_project,
    bind_repository,
    engine,
    session_root,  # noqa: F811
    monkeypatch,
    docker,
    make_lab,
    files=None,
    output="handoff",
    both_clis=False,
    second_claude=False,
):
    lab = make_lab()
    second_lab = make_lab(name="second-claude", network_name=lab.network_name) if second_claude else None
    codex_lab = make_lab(name="codex", cli="codex") if both_clis else None
    root = session_root / "repo"
    root.mkdir()
    for name, text in (
        {
            "README.md": "old\n",
            "AGENTS.md": "Rules for this repository.\n",
            "src/planner.ts": "export const plan = 1;\n",
        }
        | (files or {})
    ).items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null")

    def git(*args, cwd=root):
        return (
            subprocess.run(
                ["git", "-c", "core.hooksPath=/dev/null", *args],
                cwd=cwd,
                env=env,
                timeout=15,
                check=True,
                capture_output=True,
            )
            .stdout.decode()
            .strip()
        )

    git("init", "-q")
    git("add", "--all")
    git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "initial")
    sha = git("rev-parse", "HEAD")
    project = member_project("routed-" + uuid4().hex)
    bind_repository(project, clone_path=str(root.resolve()), remote_sha=sha)
    monkeypatch.setattr(tempfile, "tempdir", str(session_root))
    settings = Settings(
        execution="claude",
        claude_account=lab.account,
        codex_path=Path(codex_lab.binary.path) if codex_lab else None,
        codex_account=codex_lab.account if codex_lab else None,
        codex_model_cheap="gpt-5.2-codex" if codex_lab else None,
        codex_model_strong="gpt-5.2-codex" if codex_lab else None,
        data_dir=lab.data,
        key_file=session_root / "key",
        database_url="postgresql://unused",
    )
    accounts = (("claude", lab.account),)
    if second_lab is not None:
        accounts += (("claude", second_lab.account),)
    if codex_lab is not None:
        accounts += (("codex", codex_lab.account),)
    configure_selection(engine, accounts)
    store = BlobStore(lab.data)
    # Chỉ stage mà request thử chạy qua: workflow khác cũng có stage nộp cùng đầu ra.
    flow = REGISTRY.workflows["small-change"]
    stage_ids = frozenset(
        name
        for name in (*flow.planning, *flow.design.stages, *flow.per_task, *flow.final.stages)
        if output in adapter_outputs(REGISTRY.stages[name], "small-change")
    )
    assert stage_ids

    def through_stub(build, target):
        # Đọc lúc chạy: thiếu máy chủ giả thì hỏng ngay, không gọi ra nhà cung cấp thật.
        return lambda **options: build(**options, test_endpoint=target.test_endpoint)

    claude_build = claude_builder(
        engine,
        settings,
        docker,
        binary=lambda: lab.binary,
        network=lab.attached,
    )
    builds = {"claude": through_stub(claude_build, lab)}
    if codex_lab is not None:
        codex_build = cli_builder(
            "codex",
            engine,
            settings,
            docker,
            binary=lambda: codex_lab.binary,
            network=codex_lab.attached,
        )
        builds["codex"] = through_stub(codex_build, codex_lab)
    routed = RoutedAdapter(
        engine,
        settings,
        REGISTRY,
        load_context_config(Path.cwd(), REGISTRY, {}),
        store=store,
        fake=FakeAdapter(REGISTRY),
        build=builds["claude"],
        builds=builds,
        certified=CERTIFIED,
    )
    return SimpleNamespace(
        lab=lab,
        second_lab=second_lab,
        codex_lab=codex_lab,
        fake=FakeAdapter(REGISTRY),
        root=root,
        sha=sha,
        project=project,
        git=git,
        store=store,
        routed=routed,
        stage_ids=stage_ids,
    )
