"""Chuẩn bị một yêu cầu có plan thủ công rồi chạy worker sản phẩm."""

from __future__ import annotations

import hashlib
import os
import tempfile
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic, sleep
from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy import Engine, func, insert, select, text
from sqlalchemy.engine import make_url

from aegisflow.api.blobs import BlobStore
from aegisflow.context.config import load_context_config
from aegisflow.context.pack import build_pack
from aegisflow.context.source_tree import SourceTree
from aegisflow.contracts.artifacts import Acceptance, Plan, PlanTask, Security, Verify, digest_of
from aegisflow.contracts.base import canonical_json
from aegisflow.db import tables as t
from aegisflow.db.engine import make_engine
from aegisflow.db.migrate import migrate
from aegisflow.evaluation.code_map_events import count_events
from aegisflow.evaluation.code_map_repository import export_repository, validate_source_repository
from aegisflow.evaluation.code_map_tasks import hidden_check, task_text
from aegisflow.evaluation.code_map_trial import Run, Slot
from aegisflow.evaluation.skill_measurement_tasks import score_review_output
from aegisflow.execution.checks import CheckOutcome, run_verify
from aegisflow.execution.claude_build import CERTIFIED, builders
from aegisflow.execution.fake_adapter import FakeAdapter
from aegisflow.execution.fake_plan_content import _acceptance
from aegisflow.execution.routed_adapter import RoutedAdapter
from aegisflow.execution.system_stages import SystemStages
from aegisflow.orchestration.cli_scope import gate_scope
from aegisflow.orchestration.code_graph import discover
from aegisflow.orchestration.graph_cycle import GraphCycle
from aegisflow.orchestration.outputs import adapter_outputs
from aegisflow.orchestration.policy import EnginePolicy
from aegisflow.orchestration.registry import RequestFlags, load_registry
from aegisflow.orchestration.relay import relay
from aegisflow.orchestration.worker import WorkerService, run_until_idle
from aegisflow.quality.scripts import CheckScript
from aegisflow.runtime.docker import Docker, DockerError
from aegisflow.runtime.spool import replay
from aegisflow.settings import Settings


@contextmanager
def measurement_temporary_directory() -> Iterator[str]:
    old_env, old_temp = os.environ.get("TMPDIR"), tempfile.tempdir
    try:
        with tempfile.TemporaryDirectory(prefix="cm-", dir="/tmp") as folder:
            root = Path(folder).resolve()
            if (
                len(
                    os.fsencode(
                        root / "aegisflow-stage-xxxxxxxx/data/runtime" / ("a" * 16) / "run/broker.sock"
                    )
                )
                > 100
            ):
                raise ValueError("measurement_temporary_path_unsafe")
            os.environ["TMPDIR"] = str(root)
            tempfile.tempdir = str(root)
            yield folder
    finally:
        tempfile.tempdir = old_temp
        if old_env is None:
            os.environ.pop("TMPDIR", None)
        else:
            os.environ["TMPDIR"] = old_env


class MeasurementDocker(Docker):
    def __init__(self, install_id: str):
        super().__init__(install_id)
        self.measurement = uuid4().hex

    def run(self, *args: str, stdin: bytes | None = None, timeout: float = 30, check: bool = True):
        if args[0] in ("run", "create") or args[:2] in (("volume", "create"), ("network", "create")):
            index = 1 if args[0] in ("run", "create") else 2
            args = (*args[:index], *self.labels(measurement=self.measurement), *args[index:])
            labels = tuple(args[i + 1] for i, value in enumerate(args[:-1]) if value == "--label")
            if any(
                label.startswith("aegisflow.install=")
                and label != f"aegisflow.install={self.install_id}"
                or label.startswith("aegisflow.measurement=")
                and label != f"aegisflow.measurement={self.measurement}"
                for label in labels
            ):
                raise ValueError("measurement_cleanup_unsafe")
        return super().run(*args, stdin=stdin, timeout=timeout, check=check)


@contextmanager
def measurement_docker(*, install_id: str | None = None) -> Iterator[MeasurementDocker]:
    docker = MeasurementDocker(install_id or "measure-" + uuid4().hex)
    kinds = ("container", "volume", "network")
    try:
        if any(docker.owned(kind, measurement=docker.measurement) for kind in kinds):
            raise ValueError("measurement_cleanup_unsafe")
    except DockerError:
        raise ValueError("measurement_cleanup_unsafe") from None
    try:
        yield docker
    finally:
        for kind in kinds:
            for identifier in docker.owned(kind, measurement=docker.measurement):
                if kind == "container":
                    docker.run("rm", "-f", identifier)
                else:
                    docker.run(kind, "rm", identifier)


@contextmanager
def scratch_database(url: str) -> Iterator[Engine]:
    parsed = make_url(url)
    if parsed.database != "aegisflow_test" or {"dbname", "service", "options"} & parsed.query.keys():
        raise ValueError("scratch_database_required")
    admin = make_engine(url).execution_options(isolation_level="AUTOCOMMIT")
    name = "measurement_" + uuid4().hex
    engine = make_engine(
        parsed.update_query_dict({"options": f"-csearch_path={name}"}).render_as_string(hide_password=False)
    )
    try:
        with admin.connect() as conn:
            conn.execute(text(f"CREATE SCHEMA {name}"))
        with engine.begin() as conn:
            migrate(conn)
        yield engine
    finally:
        engine.dispose()
        with admin.connect() as conn:
            conn.execute(text(f"DROP SCHEMA IF EXISTS {name} CASCADE"))
        admin.dispose()


def seed(
    engine: Engine,
    store: BlobStore,
    root: Path,
    repository: Path,
    sha: str,
    slot: Slot,
    *,
    skills_enabled: bool = False,
    skill_roots: Mapping[str, Path] | None = None,
    skill_group: str | None = None,
):
    registry = load_registry(root)
    config = load_context_config(root, registry, skill_roots or {})
    if not skills_enabled:
        config = config.model_copy(update={"skills": ()})
    p, r, repository_id, task, actor, source, attempt, gate = (uuid4().hex for _ in range(8))
    workflow = "small-change"
    flow = registry.workflows[workflow]
    planning = next(s for s in flow.planning if "plan" in adapter_outputs(registry.stages[s], workflow))
    gating = next(s for s in flow.planning if registry.stages[s].kind == "gate")
    acceptance = _acceptance()
    assert acceptance.criteria[0].test is not None
    measured_text = (
        __import__("aegisflow.evaluation.skill_measurement_tasks", fromlist=["task_text"]).task_text(
            skill_group, slot.task
        )
        if skill_group is not None
        else task_text(slot.task)
    )
    criterion = acceptance.criteria[0].model_copy(
        update={
            "text": measured_text,
            "expected": "Syntax checks pass; all consumers are updated.",
            "test": acceptance.criteria[0].test.model_copy(
                update={"suite": "measurement", "test_id": "syntax"}
            ),
        }
    )
    acceptance = Acceptance(criteria=(criterion,))
    entry = (
        "app.py"
        if skill_group == "review-core"
        else "backend/aegisflow/db/engine.py"
        if slot.task == "task-1"
        else "backend/aegisflow/api/runtime_views.py"
    )
    allowed = (
        (
            entry,
            "backend/aegisflow/ask_manager/history.py",
            "backend/aegisflow/ask_manager/schedule.py",
            "backend/aegisflow/orchestration/worker.py",
        )
        if slot.task == "task-1"
        else (
            entry,
            "web/src/features/runtime/**",
            "web/src/lib/fixture/fixture-client.ts",
            "web/src/generated/api.ts",
            "contracts/**",
        )
    )
    plan = Plan(
        version=1,
        digest="0" * 64,
        base_sha=sha,
        workflow=workflow,
        acceptance_digest=digest_of(acceptance),
        config_digest=registry.digest,
        tasks=(
            PlanTask(
                key="TASK-001",
                title=measured_text,
                goal=measured_text,
                allowed_files=allowed,
                depends_on=(),
                tests=("syntax",),
                criteria=(criterion.id,),
                touches_ui=False,
                touches_backend=False,
                risk="low",
                skills=(),
            ),
        ),
        required_suites=("measurement",),
        missing_skills=(),
    )
    plan = plan.model_copy(update={"digest": digest_of(plan, {"digest"})})
    steps = registry.expand(
        workflow,
        RequestFlags(touches_ui=False, touches_backend=False, has_approved_baseline=False),
        {"TASK-001": ()},
    )
    first = next(i for i, step in enumerate(steps) if step.task_key == "TASK-001")
    pack = build_pack(SourceTree(repository, sha), config.digest)
    with engine.begin() as conn:
        conn.execute(insert(t.project).values(id=p, name="measurement"))
        conn.execute(insert(t.stream_counter).values(project_id=p))
        conn.execute(insert(t.actor).values(id=actor, kind="owner", name="measurement"))
        conn.execute(insert(t.project_member).values(project_id=p, actor_id=actor))
        conn.execute(
            insert(t.repository_profile).values(
                project_id=p, ref=repository_id, can_read=True, can_push=False, can_open_pr=False
            )
        )
        conn.execute(
            insert(t.repository_binding).values(
                project_id=p,
                id=repository_id,
                url="https://github.com/example/measurement",
                identity=repository_id,
                default_branch="main",
                profile_ref=repository_id,
                permissions={"can_read": True, "can_push": False, "can_open_pr": False},
                permission_revision=1,
                epoch=0,
                revision=1,
                status="ready",
                clone_path=str(repository),
                remote_sha=sha,
            )
        )
        conn.execute(
            insert(t.request).values(
                project_id=p,
                id=r,
                key="REQ-001",
                title=task_text(slot.task),
                workflow=workflow,
                status="running",
                base_sha=sha,
                head_sha=sha,
                cursor=first,
            )
        )
        conn.execute(
            insert(t.task).values(
                project_id=p,
                request_id=r,
                id=task,
                key="TASK-001",
                title=task_text(slot.task),
                status="planned",
                revision=1,
                token_estimate=10000,
            )
        )
        conn.execute(
            insert(t.stage_run).values(
                project_id=p,
                request_id=r,
                id=source,
                stage_id=planning,
                scope="request",
                status="succeeded",
                revision=1,
                plan_version=1,
            )
        )
        conn.execute(
            insert(t.attempt).values(
                project_id=p,
                request_id=r,
                id=attempt,
                stage_run_id=source,
                generation=1,
                policy_epoch=0,
                ended_at=datetime.now(UTC),
            )
        )
        plan_id = None
        for kind, value in (
            ("plan", plan),
            ("acceptance", acceptance),
            ("context_pack", pack),
            ("requirements", task_text(slot.task)),
            ("plan_md", task_text(slot.task)),
        ):
            raw = value.encode() if isinstance(value, str) else canonical_json(value.model_dump(mode="json"))
            digest = store.write(raw)
            artifact_id = uuid4().hex
            conn.execute(
                insert(t.artifact).values(
                    project_id=p,
                    request_id=r,
                    id=artifact_id,
                    stage_run_id=source,
                    attempt_id=attempt,
                    kind=kind,
                    schema_version=1,
                    scope="request",
                    base_sha=sha,
                    snapshot_id="measurement",
                    sha256=digest,
                    blob_sha256=digest,
                    size_bytes=len(raw),
                    media_type="text/plain" if isinstance(value, str) else "application/json",
                    content=None if isinstance(value, str) else value.model_dump(mode="json"),
                    producer="worker",
                )
            )
            if kind == "plan":
                plan_id = artifact_id
        conn.execute(
            insert(t.plan).values(
                project_id=p,
                request_id=r,
                version=1,
                artifact_id=plan_id,
                digest=plan.digest,
                payload=plan.model_dump(mode="json"),
            )
        )
        conn.execute(
            insert(t.stage_run).values(
                project_id=p,
                request_id=r,
                id=gate,
                stage_id=gating,
                scope="request",
                status="succeeded",
                revision=1,
                plan_version=1,
            )
        )
        # Lượt đo dùng chung một kho và một plan: duyệt sẵn cho cả hai CLI, đúng như cổng Plan thật.
        plan_row = conn.execute(select(t.plan).where(t.plan.c.request_id == r)).one()
        scope = gate_scope(conn, registry, plan_row, ("claude", "codex"))
        conn.execute(
            insert(t.gate).values(
                project_id=p,
                request_id=r,
                gate_run_id=gate,
                kind="plan",
                target_revision=1,
                revision=1,
                digest=plan.digest,
                blockers=[],
                **scope,
            )
        )
        conn.execute(
            insert(t.approval).values(
                project_id=p,
                request_id=r,
                id=uuid4().hex,
                gate_run_id=gate,
                gate="plan",
                target_id=r,
                revision=1,
                digest=plan.digest,
                decision="approved",
                actor_id=actor,
                active=True,
                **scope,
            )
        )
    return p, r, repository_id, registry, config


# Bộ công khai chỉ kiểm cú pháp; phép kiểm kín được chép sau khi worker đã dừng.
SYNTAX = """import ast,pathlib,sys,xml.etree.ElementTree as E
bad = 0
for p in pathlib.Path('backend/aegisflow').rglob('*.py'):
 try: ast.parse(p.read_text())
 except SyntaxError: bad += 1
root=E.Element('testsuite', tests='1', failures=str(int(bool(bad))))
case=E.SubElement(root,'testcase',name='syntax',classname='measurement')
if bad: E.SubElement(case,'failure',message='syntax')
E.ElementTree(root).write(sys.argv[1])
sys.exit(bool(bad))
"""


def guard_builder(engine, project, arm, build, missing=None):
    def guarded(**kwargs):
        if arm == "on":
            with engine.connect() as conn:
                parts = conn.scalar(
                    select(t.context_manifest.c.parts)
                    .where(t.context_manifest.c.project_id == project)
                    .order_by(t.context_manifest.c.created_at.desc())
                    .limit(1)
                )
            if not parts or not any(part["kind"] == "code_map" and part["tokens"] > 0 for part in parts):
                if missing is not None:
                    missing.append(True)
                raise ValueError("measurement_map_prompt_missing")
        return build(**kwargs)

    return guarded


def execute(
    slot: Slot,
    *,
    root: Path,
    scratch_url: str,
    base: Settings,
    dry_run: bool,
    cli: str,
    skill_group: str | None = None,
    source_repository: Path | None = None,
) -> Run:
    from aegisflow.evaluation.code_map_fake import fake_builder
    from aegisflow.evaluation.skill_measurement import load_skill_groups, run_configuration

    source_repository = source_repository if source_repository is not None else root
    validate_source_repository(source_repository)
    if (
        not dry_run
        and len(os.fsencode(base.data_dir.resolve() / "runtime" / ("a" * 16) / "run/broker.sock")) > 100
    ):
        raise ValueError("measurement_temporary_path_unsafe")
    with (
        measurement_temporary_directory() as temporary,
        scratch_database(scratch_url) as engine,
    ):
        folder = Path(temporary)
        run_root = run_configuration(root, folder, skill_group, slot.arm) if skill_group is not None else root
        review_mode = skill_group == "review-core"
        repository = folder / "repository"
        overlay = None
        if review_mode:
            from aegisflow.evaluation.skill_measurement_tasks import review_patch

            review_fixture = review_patch(folder / "review-fixture", slot.task)
            overlay = {"app.py": (review_fixture / "app.py").read_text()}
        sha = export_repository(source_repository, repository, overlay=overlay)
        settings = base.model_copy(
            update={
                "code_map_prompt": slot.arm if skill_group is None else "off",
                "impact_check": True,
                "database_url": engine.url.render_as_string(hide_password=False),
            }
        )
        if dry_run:
            settings = settings.model_copy(update={"data_dir": folder / "data", "key_file": folder / "key"})
        if review_mode:
            gitleaks = folder / "tools/gitleaks"
            gitleaks.parent.mkdir(parents=True, exist_ok=True)
            gitleaks.write_text("measurement stub")
            semgrep = folder / "tools/semgrep"
            semgrep.mkdir()
            settings = settings.model_copy(update={"gitleaks_path": gitleaks, "semgrep_venv": semgrep})
        store = BlobStore(settings.data_dir)
        network = None
        started = monotonic()
        with measurement_docker() as docker:
            p, r, repository_id, registry, config = seed(
                engine,
                store,
                run_root,
                repository,
                sha,
                slot,
                skills_enabled=skill_group is not None,
                skill_roots=settings.parsed_skill_roots(),
                skill_group=skill_group,
            )
            if dry_run:
                build, policy, network = fake_builder(
                    engine, settings, docker, folder, slot, review_mode=review_mode
                )
                available = {"claude": build}
            else:
                origin = make_engine(base.database_url)
                try:
                    with origin.connect() as conn, engine.begin() as target:
                        for table in (t.runtime_profile, t.runtime_account, t.runtime_account_model):
                            for row in conn.execute(select(table)).mappings():
                                target.execute(insert(table).values(**dict(row)))
                finally:
                    origin.dispose()
                available = builders(engine, settings, docker)
                policy = EnginePolicy(
                    select_accounts=True,
                    model_defaults=tuple(
                        (cli, tier, base.model_for(cli, tier)) for tier in ("cheap", "strong")
                    ),
                )
            compiled_skill_files: tuple[str, ...] = ()
            if skill_group is not None:
                from aegisflow.context import agent_versions

                bundle = agent_versions.installed_bundle(run_root, settings)
                group_skill_ids = load_skill_groups(root).groups[skill_group].skills
                compiled_skill_files = tuple(
                    item.path
                    for item in bundle.files
                    if slot.arm == "on"
                    and any(
                        item.path.startswith(f"skills/builtin/{skill_id}/") for skill_id in group_skill_ids
                    )
                )
            missing: list[bool] = []
            map_arm = slot.arm if skill_group is None else "off"
            available = {
                name: guard_builder(engine, p, map_arm, build, missing) for name, build in available.items()
            }
            script = CheckScript(
                id="measurement",
                suite="measurement",
                argv=("python", "-c", SYNTAX, "{report}"),
                timeout_s=60.0,
                needs=(),
            )

            def verify(**kwargs):
                return run_verify(
                    **(
                        kwargs
                        | {"scripts": (script,), "command_checks": (), "packages_on": False, "install": None}
                    )
                )

            def clean_measurement_security(**kwargs):
                security = Security(findings=(), llm_notes="Isolated review measurement", passed=True)
                return CheckOutcome(
                    outputs={"security.json": canonical_json(security.model_dump(mode="json"))},
                    head_sha=kwargs["candidate"].head_sha,
                    error_kind=None,
                    detail=None,
                )

            if review_mode:
                system = SystemStages(
                    engine,
                    store,
                    settings,
                    root=run_root,
                    docker=docker,
                    registry=registry,
                    context_config=config,
                    verify=verify,
                    security=clean_measurement_security,
                )
            else:
                system = SystemStages(
                    engine,
                    store,
                    settings,
                    root=run_root,
                    docker=docker,
                    registry=registry,
                    context_config=config,
                    verify=verify,
                )
            adapter = RoutedAdapter(
                engine,
                settings,
                registry,
                config,
                store=store,
                fake=FakeAdapter(registry),
                build=available["claude"],
                builds=available,
                certified=CERTIFIED,
                system_stages=system,
            )
            service = WorkerService(
                engine,
                store,
                adapter,
                registry,
                policy,
                settings.database_url,
                docker=docker,
                data_dir=settings.data_dir,
                settings=settings,
            )
            if map_arm == "on":
                with engine.begin() as conn:
                    discover(conn)
                cycle = GraphCycle(engine, settings.data_dir, docker.install_id, image=settings.graph_image)
                cycle.run(lambda: False)
                with engine.connect() as conn:
                    state = conn.scalar(
                        select(t.code_graph.c.state).where(
                            t.code_graph.c.project_id == p, t.code_graph.c.commit_sha == sha
                        )
                    )
                if state != "ready":
                    raise ValueError("measurement_graph_not_ready")
            deadline = monotonic() + 600
            verifies = []
            review_artifacts = []
            writes = 0
            scheduled_writes = 0
            while monotonic() < deadline:
                relay(engine, registry)
                with engine.connect() as conn:
                    verifies = conn.execute(
                        select(t.artifact)
                        .where(t.artifact.c.request_id == r, t.artifact.c.kind == "verify")
                        .order_by(t.artifact.c.created_at)
                    ).all()
                    if review_mode:
                        review_artifacts = conn.execute(
                            select(t.artifact)
                            .where(t.artifact.c.request_id == r, t.artifact.c.kind == "review")
                            .order_by(t.artifact.c.created_at)
                        ).all()
                    row = conn.execute(select(t.request).where(t.request.c.id == r)).one()
                    scheduled_writes = conn.scalar(
                        select(func.count())
                        .select_from(t.stage_run)
                        .where(
                            t.stage_run.c.request_id == r,
                            t.stage_run.c.stage_id == registry.workflows[row.workflow].per_task[0],
                        )
                    )
                    writes = conn.scalar(
                        select(func.count(func.distinct(t.stage_run.c.id)))
                        .select_from(t.attempt)
                        .join(
                            t.stage_run,
                            (t.stage_run.c.project_id == t.attempt.c.project_id)
                            & (t.stage_run.c.id == t.attempt.c.stage_run_id),
                        )
                        .where(
                            t.attempt.c.request_id == r,
                            t.stage_run.c.task_id.is_not(None),
                            t.stage_run.c.stage_id == registry.workflows[row.workflow].per_task[0],
                        )
                    )
                    review_attempt_count = (
                        conn.scalar(
                            select(func.count())
                            .select_from(t.attempt)
                            .join(
                                t.stage_run,
                                (t.stage_run.c.project_id == t.attempt.c.project_id)
                                & (t.stage_run.c.id == t.attempt.c.stage_run_id),
                            )
                            .where(
                                t.attempt.c.request_id == r,
                                t.stage_run.c.stage_id == "review",
                            )
                        )
                        if review_mode
                        else 0
                    )
                if review_mode and review_artifacts:
                    break
                if review_mode and review_attempt_count:
                    break
                if (
                    not review_mode
                    and verifies
                    and (Verify.model_validate(verifies[-1].content).passed or len(verifies) >= 2)
                ):
                    break
                if row.status in ("blocked", "failed", "cancelled") or (scheduled_writes or 0) > 2:
                    break
                processed = run_until_idle(
                    engine, store, adapter, registry, policy, limit=1, runtime=service.runtime
                )
                if missing:
                    raise ValueError("measurement_map_prompt_missing")
                if not processed:
                    sleep(0.2)
            seconds = monotonic() - started
            with engine.connect() as conn:
                usages = (
                    conn.execute(select(t.usage_record.c.payload).where(t.usage_record.c.project_id == p))
                    .scalars()
                    .all()
                )
                attempt_rows = conn.execute(
                    select(t.attempt.c.id, t.attempt.c.error_kind, t.stage_run.c.stage_id)
                    .join(
                        t.stage_run,
                        (t.stage_run.c.project_id == t.attempt.c.project_id)
                        & (t.stage_run.c.id == t.attempt.c.stage_run_id),
                    )
                    .where(t.attempt.c.request_id == r, t.attempt.c.id != seed_attempt(conn, r))
                ).all()
                attempts = tuple(SimpleNamespace(id=row[0], error_kind=row[1]) for row in attempt_rows)
                manifest_rows = conn.execute(
                    select(
                        t.context_manifest.c.stage_id,
                        t.context_manifest.c.manifest,
                        t.context_manifest.c.parts,
                    )
                    .where(t.context_manifest.c.request_id == r)
                    .order_by(t.context_manifest.c.stage_id)
                ).all()
            manifests = tuple(row.parts for row in manifest_rows)
            selected_skills = tuple(
                skill["id"] for row in manifest_rows for skill in row.manifest.get("skills", ())
            )
            skipped_skills = tuple(
                f"{item['id']}:{item['reason']}"
                for row in manifest_rows
                for item in row.manifest.get("skipped", ())
            )
            skill_tokens = sum(
                part["tokens"] for parts in manifests for part in parts if part["kind"] == "skill"
            )
            non_skill_manifest_digests = tuple(
                f"{row.stage_id}:{key}:{hashlib.sha256(canonical_json(value)).hexdigest()}"
                for row in manifest_rows
                for key, value in sorted(row.manifest.items())
                if key not in {"skills", "digest"}
            ) + tuple(
                sorted(
                    f"{row.stage_id}:part:{hashlib.sha256(canonical_json(part)).hexdigest()}"
                    for row in manifest_rows
                    for part in row.parts
                    if part["kind"] != "skill"
                )
            )
            lines = []
            for attempt in attempts:
                short = hashlib.sha256(attempt.id.encode()).hexdigest()[:16]
                spool = settings.data_dir / "runtime" / short / "state/run.spool"
                if spool.exists():
                    batch = replay(spool, 0)
                    lines.extend(
                        b"".join(f.payload for f in batch.frames if f.kind == "stdout")
                        .decode(errors="replace")
                        .splitlines()
                    )
            events = count_events(lines)
            reports = tuple(Verify.model_validate(row.content) for row in verifies)
            for attempt_row in attempt_rows:
                if attempt_row[1]:
                    print(
                        f"stage_error={attempt_row[2]} "
                        f"code={getattr(attempt_row[1], 'value', attempt_row[1])}",
                        flush=True,
                    )
            last = reports[-1] if reports else None
            hidden = False
            if last is not None and last.head_sha is not None:
                hidden_repo = folder / "result"
                hidden_repo.mkdir()
                from aegisflow.runtime.checkout import checkout

                checkout(SourceTree(repository, last.head_sha), hidden_repo)
                hidden = hidden_check(hidden_repo, slot.task, folder / "hidden")

            review_counts = None
            if review_mode and review_artifacts:
                from aegisflow.contracts.artifacts import Review

                review = Review.model_validate(review_artifacts[-1].content)
                review_counts = score_review_output(
                    slot.task, tuple(item.problem for item in review.must_fix)
                )

            def total(field):
                values = tuple(row[field] for row in usages)
                return sum(values) if values and all(v is not None for v in values) else None

            def impact_total(field):
                values = tuple(getattr(report.impact.counts, field) for report in reports if report.impact)
                return sum(values) if values else None

            return Run(
                task=slot.task,
                arm=slot.arm,
                round=slot.round,
                errors=tuple(a.error_kind for a in attempts if a.error_kind),
                input_tokens=total("input_total"),
                output_tokens=total("output_total"),
                cache_read_tokens=total("cache_read"),
                cache_write_tokens=total("cache_write"),
                seconds=seconds,
                files_read=events.files_read if lines else None,
                searches=events.searches if lines else None,
                code_map_calls=events.code_map_calls if lines else None,
                map_tokens=sum(
                    part["tokens"] for parts in manifests for part in parts if part["kind"] == "code_map"
                )
                if manifests
                else None,
                skills_attached=selected_skills,
                skills_skipped=skipped_skills,
                skill_files=compiled_skill_files,
                skill_tokens=skill_tokens,
                non_skill_manifest_digests=non_skill_manifest_digests,
                verify="passed" if last and last.passed else "failed",
                hidden_tests=(
                    "passed"
                    if (review_counts is not None and review_counts[1:] == (0, 0)) or hidden
                    else "failed"
                ),
                impact_fixed=impact_total("fixed"),
                impact_checked=impact_total("checked"),
                impact_broken=impact_total("broken"),
                impact_unknown=impact_total("unknown"),
                impact_not_checked=impact_total("not_checked"),
                rework_rounds=(
                    sum(review_counts[1:]) if review_counts is not None else max(0, (writes or 0) - 1)
                ),
                cut_off=(
                    monotonic() >= deadline
                    or (scheduled_writes or 0) > 2
                    or not usages
                    or any(u.get("total_status") != "complete" for u in usages)
                    or any(
                        a.error_kind in ("timeout", "budget", "crash", "reconciliation_required")
                        for a in attempts
                    )
                ),
            )


def seed_attempt(conn, request):
    return conn.scalar(
        select(t.artifact.c.attempt_id).where(t.artifact.c.request_id == request, t.artifact.c.kind == "plan")
    )
