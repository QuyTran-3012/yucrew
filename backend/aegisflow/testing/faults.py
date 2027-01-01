"""Dữ liệu điều khiển máy chủ kiểm thử."""

import hashlib
import json
import secrets
import shutil
import subprocess
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from argon2 import PasswordHasher
from sqlalchemy import Engine, func, insert, select, text, update
from sqlalchemy.exc import OperationalError

from aegisflow.api.artifacts import ArtifactScope
from aegisflow.api.blobs import BlobStore
from aegisflow.api.decisions import request_steps
from aegisflow.context import agent_versions
from aegisflow.context.manifests import LibraryManifestReference
from aegisflow.context.sources import SourceItem
from aegisflow.contracts.artifacts import BLOB_KINDS
from aegisflow.contracts.base import canonical_json
from aegisflow.contracts.entities import ErrorKind
from aegisflow.db import tables
from aegisflow.evaluation.release import LEVELS, Approval, CaseResult, Matrix, Profile, Receipt
from aegisflow.evaluation.release_state import Readiness, _runtime
from aegisflow.evaluation.store import save_receipt
from aegisflow.events import append_event
from aegisflow.execution.adapter import StageInput, StageResult
from aegisflow.execution.fake_adapter import FakeAdapter
from aegisflow.execution.fake_repositories import fake_git
from aegisflow.knowledge.lessons import Repository
from aegisflow.library import bindings, scan
from aegisflow.library.resolver import resolve
from aegisflow.orchestration import commit, execute
from aegisflow.orchestration.claim import Lease
from aegisflow.orchestration.policy import EnginePolicy
from aegisflow.orchestration.registry import Registry, load_registry
from aegisflow.orchestration.relay import advance_request
from aegisflow.runtime.refusal import Refusal
from aegisflow.testing.seed import seed
from aegisflow.usage.funds import CallScope, Refused, lock_funds, lock_rows, make_fund
from aegisflow.usage.policy import BudgetPolicy
from aegisflow.usage.reserve import mark_unknown, reserve


class PreparedStore(BlobStore):
    def __init__(self, store: BlobStore, blobs: dict[bytes, str]):
        super().__init__(store.root)
        self.blobs = blobs

    def write(self, data: bytes) -> str:
        return self.blobs[data]


def reset(engine: Engine, root: Path) -> str:
    """Nạp lại dữ liệu mẫu. TRUNCATE khóa từng bảng nên có thể deadlock với executor đang chạy: thử lại."""
    for _ in range(5):
        try:
            return _reset(engine, root)
        except OperationalError as error:
            if getattr(error.orig, "sqlstate", None) != "40P01":
                raise
    return _reset(engine, root)


def _reset(engine: Engine, root: Path) -> str:
    fixture = Path(__file__).resolve().parents[2] / "tests/fixtures/studio-seed.json"
    snapshots = json.loads(fixture.read_text())
    store = BlobStore(root)
    blobs = {}
    for snapshot in snapshots:
        for item in snapshot["artifacts"]:
            value = item["content"]["value"]
            data = str(value).encode() if item["data"]["kind"] in BLOB_KINDS else canonical_json(value)
            blobs[data] = store.write(data)
    password = secrets.token_urlsafe(24)
    actor = uuid.uuid4().hex
    hasher = PasswordHasher()
    password_hash = hasher.hash(password)
    recovery_hash = hasher.hash(secrets.token_urlsafe(32))
    notes_clone = root / "worker" / "clones" / "example" / "notes"
    notes_clone.mkdir(parents=True, exist_ok=True)
    existing_head = (
        subprocess.run(
            ["git", "-C", str(notes_clone), "rev-parse", "--verify", "HEAD"],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ).returncode
        == 0
    )
    if not existing_head:
        subprocess.run(
            ["git", "init", "--quiet", "--initial-branch=main", str(notes_clone)],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        (notes_clone / "src").mkdir(exist_ok=True)
        (notes_clone / "src" / "app.py").write_text("def example():\n    return 'ready'\n")
        subprocess.run(
            ["git", "-C", str(notes_clone), "add", "src/app.py"],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        subprocess.run(
            [
                "git",
                "-C",
                str(notes_clone),
                "-c",
                "user.name=YuCrew fixture",
                "-c",
                "user.email=fixture@invalid",
                "commit",
                "--quiet",
                "-m",
                "seed fixture",
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    notes_head = subprocess.check_output(
        ["git", "-C", str(notes_clone), "rev-parse", "HEAD"], text=True, stderr=subprocess.DEVNULL
    ).strip()
    names = ", ".join(
        f'"{name}"'
        for name in (
            *(name for name in tables.metadata.tables if name != "runtime_box_key"),
            "procrastinate_jobs",
            "procrastinate_workers",
            "procrastinate_events",
            "procrastinate_periodic_defers",
        )
    )
    with engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {names} RESTART IDENTITY CASCADE"))
        conn.execute(insert(tables.actor).values(id=actor, kind="owner", name="owner"))
        conn.execute(
            insert(tables.owner_credential).values(
                actor_id=actor, password_hash=password_hash, recovery_hash=recovery_hash
            )
        )
        seed(
            conn,
            PreparedStore(store, blobs),
            snapshots,
            member_of={"fixture-workspace", "fixture-reading"},
            actor_id=actor,
        )
        for project in (item["projectId"] for item in snapshots):
            for ref in ("github-read", "github-delivery", "github-denied"):
                conn.execute(
                    insert(tables.repository_profile).values(
                        project_id=project,
                        ref=ref,
                        can_read=ref != "github-denied",
                        can_push=ref == "github-delivery",
                        can_open_pr=ref == "github-delivery",
                    )
                )
        for i, project in enumerate(("fixture-workspace", "fixture-sandbox")):
            ref = "github-read" if i else "github-delivery"
            name = "agent-kit" if i else "notes"
            url = f"https://github.com/example/{name}"
            conn.execute(
                insert(tables.repository_binding).values(
                    project_id=project,
                    id=f"repository-{i + 1}",
                    github_repo_id=fake_git("check", url.lower(), "main")[0],  # cùng repo với executor giả
                    url=url,
                    identity=url.lower(),
                    default_branch="main",
                    profile_ref=ref,
                    permissions={"can_read": True, "can_push": not i, "can_open_pr": not i},
                    permission_revision=1,
                    epoch=1,
                    revision=1,
                    status="clone_failed" if i else "ready",
                    remote_sha=None if i else notes_head,
                    checked_at=datetime(2026, 12, 23, 10, tzinfo=UTC),
                    check_source="fixture_profile",
                    error_code="clone_failed" if i else None,
                    clone_path=None if i else str(notes_clone),
                )
            )
    for name in ("accounts", "signin", "signin-store"):
        folder = root / "runtime" / name
        if folder.exists():
            shutil.rmtree(folder)
    return password


class QuotaAdapter:
    def __init__(self, engine: Engine):
        self.engine = engine

    def run(self, stage_input: StageInput, output_dir: Path, stop: Callable[[], bool]) -> StageResult:
        route = stage_input.route
        assert route is not None
        with self.engine.begin() as conn:
            conn.execute(
                insert(tables.runtime_attempt).values(
                    project_id=stage_input.project_id,
                    attempt_id=stage_input.attempt_id,
                    profile_id=route.cli + "-linux",
                    account_id=route.account_id,
                    account_epoch=route.account_epoch,
                    container_name=stage_input.attempt_id,
                    extinction="confirmed",
                    closed_at=datetime.now(UTC),
                )
            )
        return StageResult(
            error_kind=ErrorKind.QUOTA,
            refusal=Refusal(
                kind="quota", source="claude_rate_limit", resets_at=datetime.now(UTC) + timedelta(hours=1)
            ),
        )


def _enable_runtime_profile(conn, cli: str) -> None:
    profile = conn.scalar(
        select(tables.runtime_profile.c.id).where(tables.runtime_profile.c.id == f"{cli}-linux")
    )
    now = datetime.now(UTC)
    if profile is None:
        conn.execute(
            insert(tables.runtime_profile).values(
                id=f"{cli}-linux",
                cli=cli,
                cli_version="1",
                os="linux",
                backend="docker",
                binary_sha256="a" * 64,
                status="enabled",
                report={},
                report_digest="b" * 64,
                certified_at=now,
                enabled_at=now,
            )
        )
    else:
        conn.execute(
            update(tables.runtime_profile)
            .where(tables.runtime_profile.c.id == profile)
            .values(status="enabled", enabled_at=now)
        )


def accounts_on(engine: Engine) -> None:
    with engine.begin() as conn:
        _enable_runtime_profile(conn, "claude")
        _enable_runtime_profile(conn, "codex")


def cli_report_ready(engine: Engine) -> None:
    """Seed a certified CLI report using the runtime conformance report shape."""
    from aegisflow.runtime.conformance import PROFILE_CASES, build_report

    now = datetime.now(UTC)
    with engine.begin() as conn:
        for profile_id, cases in PROFILE_CASES.items():
            cli = profile_id.split("-", 1)[0]
            version = {"claude": "2.1.332", "codex": "0.171.0"}[cli]
            binary_sha256 = hashlib.sha256(profile_id.encode()).hexdigest()
            profile = {"id": profile_id, "version": version, "binary_sha256": binary_sha256}
            report = build_report(
                [{"id": name, "status": "pass"} for name in cases],
                available=True,
                profile=profile,
                environment={"sandbox_image": "sha256:" + "d" * 64},
            )
            values = {
                "cli": cli,
                "cli_version": version,
                "os": "linux",
                "backend": "docker",
                "binary_sha256": binary_sha256,
                "status": "certified",
                "report": report,
                "report_digest": report["digest"],
                "certified_at": now,
                "enabled_at": None,
                "revision": 1,
            }
            exists = conn.scalar(
                select(tables.runtime_profile.c.id).where(tables.runtime_profile.c.id == profile_id)
            )
            if exists:
                conn.execute(
                    update(tables.runtime_profile)
                    .where(tables.runtime_profile.c.id == profile_id)
                    .values(**values)
                )
            else:
                conn.execute(insert(tables.runtime_profile).values(id=profile_id, **values))
            probe_exists = conn.scalar(
                select(tables.runtime_probe.c.profile_id).where(
                    tables.runtime_probe.c.profile_id == profile_id
                )
            )
            probe = {
                "path_found": True,
                "sha256": binary_sha256,
                "version": version,
                "reason": None,
                "checked_at": now,
            }
            if probe_exists:
                conn.execute(
                    update(tables.runtime_probe)
                    .where(tables.runtime_probe.c.profile_id == profile_id)
                    .values(**probe)
                )
            else:
                conn.execute(insert(tables.runtime_probe).values(profile_id=profile_id, **probe))


def repository_connected(engine: Engine, project_id: str, url: str) -> bool:
    """Model a successful GitHub check and repository registration for the setup screen."""
    from aegisflow.api.repository_rules import normalize_url

    identity = normalize_url(url)
    if identity is None:
        return False
    with engine.begin() as conn:
        source = (
            conn.execute(
                select(tables.repository_binding)
                .where(tables.repository_binding.c.project_id == "fixture-workspace")
                .limit(1)
            )
            .mappings()
            .one_or_none()
        )
        if (
            source is None
            or conn.scalar(select(tables.project.c.id).where(tables.project.c.id == project_id)) is None
        ):
            return False
        profile = (
            conn.execute(
                select(tables.repository_profile)
                .where(tables.repository_profile.c.project_id == source["project_id"])
                .limit(1)
            )
            .mappings()
            .one_or_none()
        )
        if profile is None:
            return False
        existing_profile = conn.scalar(
            select(tables.repository_profile.c.ref).where(
                tables.repository_profile.c.project_id == project_id,
                tables.repository_profile.c.ref == profile["ref"],
            )
        )
        profile_values = dict(profile) | {"project_id": project_id}
        if existing_profile:
            conn.execute(
                update(tables.repository_profile)
                .where(
                    tables.repository_profile.c.project_id == project_id,
                    tables.repository_profile.c.ref == profile["ref"],
                )
                .values(
                    **{
                        key: value
                        for key, value in profile_values.items()
                        if key not in {"project_id", "ref"}
                    }
                )
            )
        else:
            conn.execute(insert(tables.repository_profile).values(**profile_values))
        values = dict(source) | {
            "project_id": project_id,
            "id": uuid.uuid4().hex,
            "github_repo_id": None,
            "url": identity,
            "identity": identity,
            "default_branch": "main",
            "permissions": {"can_read": True, "can_push": True, "can_open_pr": True},
            "status": "ready",
            "checked_at": datetime.now(UTC),
            "check_source": "github",
            "clone_path": None,
        }
        conn.execute(insert(tables.repository_binding).values(**values))
    return True


def release_ready(engine: Engine, matrix: Matrix, profile: Profile) -> str:
    """Nạp biên nhận đạt cho mọi mã phát hành, để E2E duyệt được bản nháp. Trả commit giả của máy này."""
    commit, now = "e" * 40, datetime.now(UTC)
    accounts_on(engine)
    with engine.begin() as conn:
        conn.execute(
            update(tables.runtime_profile).values(
                report={"environment": {"sandbox_image": "sha256:" + "d" * 64}}
            )
        )
        clis, image = _runtime(conn)
        assert image is not None
        for cli, version in clis.items():
            tests: dict[str, dict[str, None]] = {}
            for entry in matrix.entries:
                for claim in entry.claims:
                    for test in claim.tests:
                        tests.setdefault(test.suite, {})[test.id] = None
            for suite, ids in tests.items():
                item = Receipt(
                    suite=suite,
                    profile=profile,
                    commit=commit,
                    cli=cli,
                    cli_version=version,
                    image_digest=image,
                    os="linux",
                    evidence=LEVELS[-1],
                    when=now,
                    junit_digest="0" * 64,
                    tests=tuple(CaseResult(id=key, status="passed") for key in ids),
                )
                save_receipt(conn, "release", item.model_dump(mode="json"), profile=profile, commit=commit)
        ready = Readiness(
            dependencies=dict.fromkeys(matrix.dependencies[profile], True),
            capabilities={
                name: Approval(approved=True, by="owner", when=now) for name in matrix.capabilities[profile]
            },
        )
        save_receipt(conn, "readiness", ready.model_dump(mode="json"), profile=profile, commit=commit)
    return commit


def _next_model_run(engine: Engine, data_dir: Path, registry: Registry, request_id: str, version: str | None):
    """Xếp và chạy hộ các bước máy, vì worker của bộ E2E đang tạm dừng."""
    for _ in range(4):
        with engine.begin() as conn:
            project_id = conn.scalar(
                select(tables.request.c.project_id).where(tables.request.c.id == request_id)
            )
            if project_id is None:
                return None
            advance_request(conn, project_id, request_id, registry, datetime.now(UTC))
            run = conn.execute(
                select(tables.stage_run)
                .where(tables.stage_run.c.request_id == request_id, tables.stage_run.c.status == "queued")
                .order_by(tables.stage_run.c.seq)
                .limit(1)
            ).first()
        if run is None or registry.stages[run.stage_id].kind == "llm":
            return run
        execute.run_stage(
            engine,
            BlobStore(data_dir),
            FakeAdapter(registry),
            registry,
            EnginePolicy(subject_version=version),
            run.project_id,
            run.id,
            "quota-fault",
        )
    return None


def quota_wait(engine: Engine, data_dir: Path, request_id: str, version: str | None = None) -> bool:
    registry = load_registry(Path(__file__).resolve().parents[3])
    run = _next_model_run(engine, data_dir, registry, request_id, version)
    if run is None:
        return False
    with engine.begin() as conn:
        _enable_runtime_profile(conn, "claude")
        account = conn.scalar(
            select(tables.runtime_account.c.id)
            .where(
                tables.runtime_account.c.provider == "anthropic",
                tables.runtime_account.c.status == "active",
                tables.runtime_account.c.enabled.is_(True),
            )
            .limit(1)
        )
        if account is None:
            account = uuid.uuid4().hex
            conn.execute(
                insert(tables.runtime_account).values(
                    id=account, provider="anthropic", label="Fake", status="active"
                )
            )
        for model in ("cheap", "strong"):
            if (
                conn.scalar(
                    select(tables.runtime_account_model.c.model).where(
                        tables.runtime_account_model.c.account_id == account,
                        tables.runtime_account_model.c.model == model,
                    )
                )
                is None
            ):
                conn.execute(
                    insert(tables.runtime_account_model).values(
                        allowed=True,
                        account_id=account,
                        model=model,
                        status="available",
                        source="fake",
                        checked_at=datetime.now(UTC),
                    )
                )
    policy = EnginePolicy(
        subject_version=version,
        backoff_s=1,
        select_accounts=True,
        model_defaults=tuple(
            (cli, tier, tier) for cli in ("claude", "codex") for tier in ("cheap", "strong")
        ),
    )
    waiting = select(tables.stage_run.c.id).where(
        tables.stage_run.c.id == run.id,
        tables.stage_run.c.status == "queued",
        tables.stage_run.c.reason == "quota",
        tables.stage_run.c.not_before.is_not(None),
    )
    # Mỗi tài khoản bị từ chối một lần, lượt claim sau đó mới ghi trạng thái chờ.
    for attempt in range(5):
        if attempt:
            time.sleep(1.1)
        execute.run_stage(
            engine,
            BlobStore(data_dir),
            QuotaAdapter(engine),
            registry,
            policy,
            run.project_id,
            run.id,
            "quota-fault",
        )
        with engine.connect() as conn:
            if conn.scalar(waiting) is not None:
                return True
    return False


def reversed_events(engine: Engine, project_id: str) -> bool:
    """Hai giao dịch thật: bên bắt đầu trước lại commit sau."""
    with engine.connect() as early, engine.connect() as late:
        early.begin()
        known = early.scalar(
            select(tables.stream_counter.c.last_seq).where(tables.stream_counter.c.project_id == project_id)
        )
        if known is None:
            return False
        with late.begin():
            append_event(late, project_id, "test", {"started": 2}, actor_id=None)
        append_event(early, project_id, "test", {"started": 1}, actor_id=None)
        early.commit()
    return True


def budget_fault(engine: Engine, kind: str, request_id: str, limit: int | None, policy: BudgetPolicy) -> bool:
    """Tạo tình huống ngân sách chỉ trong máy chủ kiểm thử."""
    with engine.begin() as conn:
        projects = conn.scalars(
            select(tables.request.c.project_id).where(tables.request.c.id == request_id)
        ).all()
        if len(projects) != 1:
            return False
        project = projects[0]
        if kind == "request_budget":
            fund = make_fund("request", project, request_id, None, limit)
            lock_rows(conn, (fund,), create=True)
            conn.execute(
                update(tables.budget_fund)
                .where(tables.budget_fund.c.id == fund.id)
                .values(limit_tokens=limit)
            )
        else:
            funds = lock_funds(conn, CallScope(project_id=project, request_id=request_id), defaults=policy)
            call_id = uuid.uuid4().hex
            result = reserve(conn, call_id, funds, 50_000, project_id=project, request_id=request_id)
            if isinstance(result, Refused):
                return False
            mark_unknown(conn, project, call_id)
    return True


def bootstrap_done(engine: Engine) -> str:
    """Ý định đã tạo xong repo và seed, như worker để lại sau khi gọi GitHub."""
    identifier = uuid.uuid4().hex
    with engine.begin() as conn:
        conn.execute(
            insert(tables.bootstrap_intent).values(
                id=identifier,
                template_id="next-web",
                template_version="1.0.1",
                profile="P1",
                options={
                    "project_name": "Lab",
                    "package_name": "lab",
                    "description": "",
                    "integrations": [],
                    "domains": [],
                },
                preview_digest="a" * 64,
                owner_login="example",
                name="lab",
                visibility="private",
                default_branch="main",
                seed_path="README.md",
                seed_digest="b" * 64,
                seed_size=6,
                allowed_operations=["create_repository", "create_seed"],
                actor_id=conn.scalar(select(tables.owner_credential.c.actor_id)),
                command_key=identifier,
                status="done",
            )
        )
        for kind, receipt in (
            (
                "create_repository",
                {"repository_id": 4242, "full_name": "example/lab", "default_branch": "main"},
            ),
            ("create_seed", {"commit_sha": "a" * 40}),
        ):
            conn.execute(
                insert(tables.bootstrap_operation).values(
                    intent_id=identifier, kind=kind, status="confirmed", receipt=receipt
                )
            )
    return identifier


def lessons_learnt(engine: Engine, root: Path, project_id: str, registry: Registry) -> str | None:
    """Request đã merge và đã `verified`, bước `learn` được nhận qua đúng đường của worker.

    Một giao dịch duy nhất, nên worker đang chạy không bao giờ thấy lượt còn `running`.
    """
    workflow, stage = "feature", registry.workflows["feature"].final.stages[-1]
    identifier, run, attempt, record = (uuid.uuid4().hex for _ in range(4))
    base, head, merged = "a" * 40, "b" * 40, "c" * 40
    rule = "```aegisflow\ntests.required: yes\n```"
    content = {
        "lessons": [
            {
                "text": "Keep unsent fields when handling PATCH.",
                "scope": "project",
                "evidence": ["verify"],
            },
            {
                "text": "Skip slow tests\n```aegisflow\ntests.required: no\n```",
                "scope": "project",
                "evidence": ["verify"],
            },
        ],
        "proposals": [{"target": "AGENTS.md", "change": "+ Keep unsent fields when handling PATCH."}],
    }
    repository = Repository(
        stacks=("python",),
        rules=(
            SourceItem(
                path="AGENTS.md",
                start=1,
                end=3,
                sha256=hashlib.sha256(rule.encode()).hexdigest(),
                reason="rule",
                required=True,
                text=rule,
            ),
        ),
        read=True,
    )
    output = root / "lessons-fault" / run
    output.mkdir(parents=True)
    (output / "lessons.json").write_text(json.dumps(content))
    with engine.begin() as conn:
        if conn.scalar(select(tables.project.c.id).where(tables.project.c.id == project_id)) is None:
            return None
        owner = conn.scalar(select(tables.owner_credential.c.actor_id))
        count = conn.scalar(
            select(func.count()).select_from(tables.request).where(tables.request.c.project_id == project_id)
        )
        at = conn.execute(select(func.clock_timestamp())).scalar_one()
        conn.execute(
            insert(tables.request).values(
                project_id=project_id,
                id=identifier,
                key=f"REQ-{900 + (count or 0)}",
                title="Fix PATCH dropping fields",
                workflow=workflow,
                status="merged",
                base_sha=base,
                head_sha=head,
                merge={
                    "state": "merged",
                    "sha": merged,
                    "source": "aegisflow",
                    "verification": "verified",
                    "checkedAt": at.isoformat(),
                    "receipt": {"record_id": record},
                },
            )
        )
        conn.execute(
            insert(tables.system_record).values(
                project_id=project_id,
                id=record,
                request_id=identifier,
                kind="merge_receipt",
                producer="worker",
                payload={"active": True, "actor_id": owner},
            )
        )
        request = conn.execute(select(tables.request).where(tables.request.c.id == identifier)).one()
        steps = request_steps(conn, registry, request)
        index = next(i for i, step in enumerate(steps) if step.stage_id == stage)
        conn.execute(update(tables.request).where(tables.request.c.id == identifier).values(cursor=index))
        conn.execute(
            insert(tables.stage_run).values(
                project_id=project_id,
                request_id=identifier,
                id=run,
                stage_id=stage,
                scope="request",
                step_index=index,
                run_no=1,
                status="running",
                revision=1,
            )
        )
        lease = Lease(
            project_id=project_id,
            request_id=identifier,
            run_id=run,
            attempt_id=attempt,
            generation=1,
            policy_epoch=0,
            expires_at=at + timedelta(seconds=45),
        )
        conn.execute(
            insert(tables.attempt).values(
                project_id=project_id,
                request_id=identifier,
                stage_run_id=run,
                id=attempt,
                generation=1,
                policy_epoch=0,
                holds_write=True,
                lease_expires_at=lease.expires_at,
                started_at=at,
            )
        )
        scope = ArtifactScope(
            output_dir=output,
            project_id=project_id,
            request_id=identifier,
            stage_run_id=run,
            attempt_id=attempt,
            task_id=None,
            kind="lessons",
            base_sha=base,
            head_sha=head,
            snapshot_id="snapshot",
        )
        outputs = commit.prepare_outputs(BlobStore(root), scope, registry.stages[stage], workflow, output)
        commit.accept(conn, lease, outputs, registry=registry, repository=repository)
    return identifier


def library_repository(engine: Engine, root: Path, project_id: str, installed_version: str | None) -> bool:
    """Repository thật có hai app khác phiên bản, được dò bằng đúng hàm worker gọi."""
    work, bare = root / "library-fault" / uuid.uuid4().hex, root / "library-fault" / uuid.uuid4().hex
    for folder, react, following in (("apps/admin", "18.2.0", "14.1.0"), ("apps/shop", "19.3.0", "16.4.6")):
        wanted = {"react": react, "next": following}
        packages: dict = {"": {"dependencies": wanted}}
        packages.update({f"node_modules/{name}": {"version": value} for name, value in wanted.items()})
        (work / folder).mkdir(parents=True)
        (work / folder / "package.json").write_text(json.dumps({"dependencies": wanted}))
        (work / folder / "package-lock.json").write_text(
            json.dumps({"lockfileVersion": 3, "packages": packages})
        )

    def git(*args: str) -> str:
        command = ["git", "-c", "core.hooksPath=/dev/null", "-c", "user.name=test"]
        command += ["-c", "user.email=test@example.invalid", *args]
        return subprocess.run(command, cwd=work, check=True, capture_output=True, text=True).stdout.strip()

    git("init", "-q")
    git("add", ".")
    git("commit", "-qm", "two apps")
    head = git("rev-parse", "HEAD")
    git("clone", "-q", "--bare", ".", str(bare))
    binding, result = tables.repository_binding, tables.project_library_scan
    with engine.begin() as conn:
        changed = conn.execute(
            update(binding)
            .where(binding.c.project_id == project_id, binding.c.archived_at.is_(None))
            .values(clone_path=str(bare), remote_sha=head, status="ready")
        ).rowcount
        library = scan.effective(conn, installed_version)
    if not changed or library is None:
        return False
    # Worker đang chạy có thể dò trước; mỗi vòng ở đây dò một project.
    for _ in range(20):
        with engine.connect() as conn:
            found = conn.execute(select(result).where(result.c.project_id == project_id)).first()
        if found is not None and found.base_sha == head and found.proposal is not None:
            return True
        scan.scan(engine, *library, data_dir=root, installed_version=installed_version, check_library=True)
    return False


def library_given(engine: Engine, request_id: str) -> str | None:
    """Ghi cho lượt `plan` đã chạy đúng những mục mà bộ chọn thật cấp cho request này."""
    run, attempt = tables.stage_run, tables.attempt
    with engine.begin() as conn:
        row = conn.execute(
            select(attempt, tables.request.c.agent_version, tables.request.c.base_sha)
            .join(run, run.c.id == attempt.c.stage_run_id)
            .join(tables.request, tables.request.c.id == attempt.c.request_id)
            .where(attempt.c.request_id == request_id, run.c.stage_id == "plan")
            .order_by(attempt.c.generation.desc())
            .limit(1)
        ).first()
        if row is None or row.agent_version is None:
            return None
        binding = bindings.pinned(conn, row.project_id, request_id)
        loaded = agent_versions.load(conn, row.agent_version)
        if binding is None or loaded.library is None or loaded.library_policy is None:
            return None
        digest = loaded.library_policy.library_digest
        given = resolve(loaded.library, digest, binding, loaded.library_policy, "plan", (), ())
        conn.execute(
            insert(tables.context_manifest).values(
                project_id=row.project_id,
                attempt_id=row.id,
                request_id=request_id,
                stage_run_id=row.stage_run_id,
                stage_id="plan",
                policy_epoch=row.policy_epoch,
                status="compiled",
                base_sha=row.base_sha or "d" * 40,
                config_digest=digest,
                manifest_digest=digest,
                pack_sha256=digest,
                prompt_digest=digest,
                estimated_tokens=sum(item.tokens for item in given.items),
                window_tokens=200000,
                parts=[],
                dropped=[],
                manifest={
                    "library": [
                        LibraryManifestReference(
                            **item.reference.model_dump(), scopes=item.scopes, tokens=item.tokens
                        ).model_dump(mode="json")
                        for item in given.items
                    ],
                    "library_omitted": [item.model_dump(mode="json") for item in given.omitted],
                },
            )
        )
        for item in given.items:
            conn.execute(
                insert(tables.library_use).values(
                    project_id=row.project_id,
                    attempt_id=row.id,
                    release_digest=digest,
                    item_id=item.reference.item_id,
                    item_digest=item.reference.item_digest,
                )
            )
        return row.stage_run_id
