"""Chạy các bước kiểm tra và giao kết quả xác định."""

import logging
import re
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from sqlalchemy import Engine, select

from aegisflow.api.blobs import BlobStore
from aegisflow.bootstrap.contracts import TemplateRegistry
from aegisflow.bootstrap.scaffold import (
    ScaffoldBlocked,
    TemplateDesignRejected,
    build,
    load_agreement,
    plan_outputs,
    read_base,
    task_outputs,
    with_design_decisions,
)
from aegisflow.bootstrap.templates import TemplateError, load_templates
from aegisflow.context.config import ContextConfig, load_context_config
from aegisflow.context.outputs import OutputRejected
from aegisflow.context.projection import mask_secrets
from aegisflow.context.source_tree import SourceRejected, SourceTree
from aegisflow.contracts.artifacts import Plan, Repro, SystemDesign, Verify, VerifyLibraryOmission
from aegisflow.contracts.base import digest_of
from aegisflow.contracts.entities import ErrorKind
from aegisflow.db import tables as t
from aegisflow.delivery.candidate import DeliveryRejected
from aegisflow.delivery.git import GitFailed
from aegisflow.delivery.github_api import GitHubClient
from aegisflow.delivery.scope import compare_trees
from aegisflow.delivery.transport import Transport
from aegisflow.design.qa_stage import run_browser_qa
from aegisflow.execution.adapter import LastError, StageInput, StageResult
from aegisflow.execution.checks import CheckOutcome, run_security, run_verify, stoppable_install
from aegisflow.execution.design_stage import run_design_check, run_design_stage
from aegisflow.execution.impact_check import VerifyImpact
from aegisflow.execution.pr_stage import run_open_pr
from aegisflow.execution.qa_stage import run_qa_stage
from aegisflow.execution.stage_context import StageBlocked, lease_of
from aegisflow.execution.stage_runtime import dependencies_installer
from aegisflow.execution.task_source import (
    _snapshot,
    load_candidate,
    load_task_source,
    queue_dependent_graphs,
    queue_snapshot_task_graphs,
    queue_task_graph,
    tree_sha,
)
from aegisflow.library import bindings, use
from aegisflow.library.checks import LibraryReport, run_library_checks
from aegisflow.library.resolver import ResolutionError, resolve
from aegisflow.library.serve import StageLibrary
from aegisflow.manager.plan_approval import inherited_versions
from aegisflow.orchestration.commit import LeaseLost
from aegisflow.orchestration.outputs import file_name
from aegisflow.orchestration.registry import Registry, load_registry
from aegisflow.quality.artifact_rows import artifact_rows
from aegisflow.quality.checks_config import load_checks
from aegisflow.quality.errors import ReportRejected
from aegisflow.quality.runner import INSTALL_REJECTED
from aegisflow.quality.scan_image import ScanTools
from aegisflow.quality.scripts import load_commands, load_scripts
from aegisflow.runtime.diff import DiffRejected
from aegisflow.runtime.docker import Docker
from aegisflow.runtime.sandbox import Grant
from aegisflow.settings import Settings

log = logging.getLogger(__name__)
# Mã mà giao diện có câu giải thích riêng; mã khác vẫn chỉ vào log.
LIBRARY_REASONS = frozenset(
    "library_" + code
    for code in (
        "revoked",
        "missing",
        "stale_digest",
        "digest_mismatch",
        "requires",
        "unknown_stack",
        "template",
        "conflict",
        "budget",
        "invalid",
        "tools_missing",
    )
)
OWNER_REASONS = INSTALL_REJECTED | {"dependencies_disabled", "no_test_suite"} | LIBRARY_REASONS


def _verify_passed(outcome: CheckOutcome) -> bool:
    if outcome.error_kind is not None:
        return False
    try:
        return Verify.model_validate_json(outcome.outputs["verify.json"]).passed
    except (KeyError, ValueError):
        return False


def check_packages(
    settings: Settings, attempt_id: str, stop: Callable[[], bool], *, fresh: bool = False
) -> dict:
    """Bộ cài gói và công tắc cho mọi lượt chạy kiểm của một attempt (verify và tái hiện lỗi)."""
    install = stoppable_install(
        dependencies_installer(settings, attempt_id, **({"fresh": True} if fresh else {})), attempt_id, stop
    )
    return {"install": install, "packages_on": settings.dependencies == "on"}


class SystemStages:
    def __init__(
        self,
        engine: Engine,
        store: BlobStore,
        settings: Settings,
        *,
        root: Path,
        docker: Docker | None,
        transport_for=Transport,
        github_for=GitHubClient,
        verify=run_verify,
        security=run_security,
        open_pr=run_open_pr,
        design_check=None,
        browser_qa=None,
        registry: Registry | None = None,
        context_config: ContextConfig | None = None,
        skill_roots=None,
        product_root: Path | None = None,
        templates: TemplateRegistry | None = None,
        library: StageLibrary | None = None,
    ):
        self.engine, self.store, self.settings = engine, store, settings
        self.root, self.docker = root, docker
        self.transport_for, self.github_for = transport_for, github_for
        self.verify, self.security, self.open_pr = verify, security, open_pr
        self.design_check = design_check
        self.browser_qa = browser_qa
        self.registry = registry
        self.context_config = context_config
        self.skill_roots = skill_roots
        self.library = library
        self.templates = templates
        self.product_root = product_root or root

    def _roots(self):
        return self.skill_roots if self.skill_roots is not None else self.settings.parsed_skill_roots()

    def handles(self, outputs: frozenset[str]) -> bool:
        return outputs in (
            frozenset({"verify"}),
            frozenset({"security"}),
            frozenset({"design_check", "screenshots"}),
            frozenset({"browser_qa", "screenshots"}),
        ) or (outputs == frozenset({"pr"}) and self.settings.github == "real")

    def _template(self, identifier: str, version: str):
        try:
            templates = self.templates or load_templates(self.product_root)
        except TemplateError:
            return None
        return templates.templates.get(identifier, {}).get(version)

    def generate(self, stage_input: StageInput, output_dir: Path, *, clone: Path) -> StageResult:
        """Viết plan hoặc mã của workflow `generated` từ template; không gọi model."""
        try:
            with self.engine.connect() as conn:
                agreement = load_agreement(conn, stage_input.project_id, stage_input.request_id)
            base = read_base(SourceTree(clone, stage_input.base_sha))
            scaffold = build(
                agreement, self._template(agreement.template_id, agreement.template_version), base
            )
            if stage_input.task_key is None:
                config = self.context_config or load_context_config(
                    self.root, self.registry or load_registry(self.root), self._roots()
                )
                outputs = plan_outputs(scaffold, stage_input, config.digest)
            else:
                plan = Plan.model_validate_json(stage_input.artifacts["plan"].content)
                if stage_input.workflow == "scaffold-design":
                    if "system_design" not in stage_input.artifacts:
                        raise ScaffoldBlocked("design_facts_missing")
                    design = SystemDesign.model_validate_json(stage_input.artifacts["system_design"].content)
                    if plan.design_digest != digest_of(design):
                        raise ScaffoldBlocked("stale_revision")
                    scaffold = with_design_decisions(scaffold, design)
                outputs = task_outputs(scaffold, plan, stage_input.task_key)
        except TemplateDesignRejected as error:
            return StageResult(
                error_kind=ErrorKind.DESIGN_CHECK_FAIL,
                block_reason=error.code,
                cause=LastError(code=error.code, items=error.items),
                model_called=False,
            )
        except ScaffoldBlocked as error:
            log.info("system_stage %s", error.code)
            return StageResult(
                error_kind=ErrorKind.STALE_REVISION, block_reason=error.code, model_called=False
            )
        except (DiffRejected, OutputRejected, SourceRejected):
            return StageResult(error_kind=ErrorKind.ARTIFACT_INVALID, model_called=False)
        for kind, content in outputs.items():
            (output_dir / file_name(kind)).write_bytes(content)
        return StageResult(model_called=False)

    def _library_checks(
        self,
        data: StageInput,
        clone: Path,
        grant: Grant,
        stop: Callable[[], bool],
        omitted: list[VerifyLibraryOmission],
    ) -> Callable[[str, str], LibraryReport] | None:
        library = self.library
        if library is None or not any(
            stage.stage_id == data.stage_id and "check" in stage.kinds for stage in library.policy.stages
        ):
            return None
        with self.engine.connect() as conn:
            binding = bindings.pinned(conn, data.project_id, data.request_id)
        if binding is None:
            return None
        lease = lease_of(data)
        docker = self.docker
        assert docker is not None

        def checks(base: str, head: str) -> LibraryReport:
            paths = tuple(change.path for change in compare_trees(clone, base, head, ()).changes)
            for retry in range(3):
                with self.engine.begin() as conn:
                    denied = use.withheld(
                        conn, data.project_id, data.request_id, data.attempt_id, library.policy.library_digest
                    )
                withheld: dict[str, Literal["rights", "outdated"]] = dict.fromkeys(
                    denied.outdated, "outdated"
                )
                withheld.update(dict.fromkeys(denied.rights, "rights"))
                resolution = resolve(
                    library.content,
                    library.policy.library_digest,
                    binding,
                    library.policy,
                    data.stage_id,
                    paths,
                    withheld=withheld,
                )
                references = tuple(i.reference for i in resolution.items if i.kind == "check")
                try:
                    if references:
                        with self.engine.begin() as conn:
                            use.give(conn, lease, references)
                            use.verify_live(conn, lease)
                except use.UseError as error:
                    if error.code == "library_revoked" and retry < 2:
                        continue
                    raise
                check_ids = {i.id for stack in library.content.stacks for i in stack.checks}
                omitted.extend(
                    VerifyLibraryOmission(id=o.id, reason=o.reason)
                    for o in resolution.omitted
                    if o.id in check_ids
                )
                return run_library_checks(
                    docker,
                    clone,
                    base_sha=base,
                    head_sha=head,
                    resolution=resolution,
                    tools_dir=self.settings.library_tools,
                    grant=grant,
                    stop=stop,
                )
            raise AssertionError("unreachable")

        return checks

    def run(
        self,
        stage_input: StageInput,
        output_dir: Path,
        stop: Callable[[], bool],
        *,
        clone: Path,
        outputs: frozenset[str],
    ) -> StageResult:
        try:
            if outputs == frozenset({"design_check", "screenshots"}):
                registry = self.registry or load_registry(self.root)
                return run_design_stage(
                    self.engine,
                    self.store,
                    self.settings,
                    registry,
                    self.context_config or load_context_config(self.root, registry, self._roots()),
                    root=self.root,
                    docker=self.docker,
                    design_check=self.design_check or run_design_check,
                    stage_input=stage_input,
                    output_dir=output_dir,
                    stop=stop,
                    clone=clone,
                )
            if outputs == frozenset({"browser_qa", "screenshots"}):
                registry = self.registry or load_registry(self.root)
                return run_qa_stage(
                    self.engine,
                    self.store,
                    self.settings,
                    registry,
                    self.context_config or load_context_config(self.root, registry, self._roots()),
                    root=self.root,
                    docker=self.docker,
                    qa_runner=self.browser_qa or run_browser_qa,
                    stage_input=stage_input,
                    output_dir=output_dir,
                    stop=stop,
                    clone=clone,
                )
            if outputs == frozenset({"pr"}):
                return self.open_pr(
                    self.engine,
                    data_dir=self.settings.data_dir,
                    clone=clone,
                    stage_input=stage_input,
                    output_dir=output_dir,
                    transport_for=self.transport_for,
                    github_for=self.github_for,
                    stop=stop,
                )
            if outputs == frozenset({"verify"}):
                repros = ()
                if stage_input.workflow == "bugfix" and stage_input.task_key:
                    item = stage_input.artifacts.get("repro")
                    if item is None:
                        log.info("system_stage repro_missing")
                        return StageResult(error_kind=ErrorKind.ENVIRONMENT_MISSING, model_called=False)
                    repros = (Repro.model_validate_json(item.content),)
                snapshot = _snapshot(self.engine, stage_input)
                if stage_input.workflow == "bugfix" and not stage_input.task_key:
                    with self.engine.connect() as conn:
                        request = conn.execute(
                            select(t.request).where(
                                t.request.c.project_id == stage_input.project_id,
                                t.request.c.id == stage_input.request_id,
                            )
                        ).first()
                        if request is None:
                            raise DeliveryRejected("dependency_invalid")
                        latest = {}
                        versions = inherited_versions(
                            conn, request.project_id, request.id, stage_input.plan_version
                        )
                        for row in artifact_rows(conn, request, ("repro",)):
                            if row.status == "succeeded" and row.plan_version in versions:
                                latest[row.task_key] = Repro.model_validate(row.content)
                    keys = {task.key for task in snapshot[0].tasks}
                    if not keys <= latest.keys():
                        log.info("system_stage repro_missing")
                        return StageResult(error_kind=ErrorKind.ENVIRONMENT_MISSING, model_called=False)
                    repros = tuple(latest[key] for key in sorted(keys))
                source = (
                    load_task_source(
                        self.engine, self.store, clone=clone, stage_input=stage_input, snapshot=snapshot
                    )
                    if stage_input.task_key
                    else None
                )
                if source is not None:
                    queue_task_graph(self.engine, stage_input, source.work_sha, clone)
                candidate = (
                    None
                    if source
                    else load_candidate(
                        self.engine, self.store, clone=clone, stage_input=stage_input, snapshot=snapshot
                    )
                )
                if candidate is not None:
                    queue_task_graph(self.engine, stage_input, candidate.head_sha, clone)
                    with self.engine.connect() as conn:
                        decision = conn.execute(
                            select(t.approval.c.decision, t.approval.c.head_sha)
                            .join(
                                t.stage_run,
                                (t.stage_run.c.project_id == t.approval.c.project_id)
                                & (t.stage_run.c.id == t.approval.c.gate_run_id),
                            )
                            .where(
                                t.approval.c.project_id == stage_input.project_id,
                                t.approval.c.request_id == stage_input.request_id,
                                t.approval.c.gate == "pr",
                            )
                            .order_by(t.stage_run.c.seq.desc())
                            .limit(1)
                        ).first()
                    if (
                        decision is not None
                        and decision.decision == "rejected"
                        and decision.head_sha is not None
                        and tree_sha(clone, candidate.head_sha) == tree_sha(clone, decision.head_sha)
                    ):
                        log.info("system_stage no_change")
                        return StageResult(error_kind=ErrorKind.STALE_REVISION, model_called=False)
                if self.docker is None:
                    return StageResult(error_kind=ErrorKind.ENVIRONMENT_MISSING, model_called=False)
                grant = Grant(
                    install_id=self.docker.install_id,
                    attempt_id=stage_input.attempt_id,
                    request_id=stage_input.request_id,
                    generation=stage_input.generation,
                    policy_epoch=stage_input.policy_epoch,
                    writable=False,
                )
                omitted: list[VerifyLibraryOmission] = []
                library = self._library_checks(stage_input, clone, grant, stop, omitted)
                impact = (
                    VerifyImpact(
                        self.engine,
                        self.settings,
                        stage_input,
                        snapshot[0],
                        clone,
                        self.docker.install_id,
                        stop,
                    )
                    if getattr(self.settings, "impact_check", True)
                    else None
                )
                outcome = self.verify(
                    docker=self.docker,
                    clone=clone,
                    stage_input=stage_input,
                    plan=snapshot[0],
                    scripts=load_scripts(self.root),
                    command_checks=load_commands(self.root),
                    source=source,
                    candidate=candidate,
                    grant=grant,
                    stop=stop,
                    repros=repros,
                    keep_cases=stage_input.workflow == "refactor",
                    **({"impact": impact, "impact_finish": impact.finish} if impact else {}),
                    **({"library": library} if library is not None else {}),
                    **check_packages(
                        self.settings,
                        stage_input.attempt_id,
                        stop,
                        fresh=stage_input.fresh_environment,
                    ),
                )
                if source is not None and _verify_passed(outcome):
                    queue_dependent_graphs(self.engine, self.store, clone, stage_input, snapshot)
                elif source is None and _verify_passed(outcome):
                    queue_snapshot_task_graphs(self.engine, self.store, clone, stage_input, snapshot)
                if omitted and "verify.json" in outcome.outputs:
                    report = Verify.model_validate_json(outcome.outputs["verify.json"])
                    report = report.model_copy(update={"library_omitted": tuple(omitted)})
                    outcome = outcome.model_copy(
                        update={
                            "outputs": {**outcome.outputs, "verify.json": report.model_dump_json().encode()}
                        }
                    )
            else:
                candidate = load_candidate(self.engine, self.store, clone=clone, stage_input=stage_input)
                git = shutil.which("git")
                gitleaks, semgrep = self.settings.gitleaks_path, self.settings.semgrep_venv
                if not git or not gitleaks or not gitleaks.is_file() or not semgrep or not semgrep.is_dir():
                    log.info("system_stage scanner_missing")
                    return StageResult(error_kind=ErrorKind.SECURITY_BLOCKED, model_called=False)
                if self.docker is None:
                    return StageResult(error_kind=ErrorKind.SECURITY_BLOCKED, model_called=False)
                outcome = self.security(
                    docker=self.docker,
                    clone=clone,
                    stage_input=stage_input,
                    candidate=candidate,
                    tools=ScanTools(gitleaks, Path(git), semgrep),
                    checks_config=load_checks(self.product_root),
                    rules_dir=self.product_root / "config/scan",
                    install_id=self.docker.install_id,
                    owner=stage_input.request_id,
                )
            if (
                outcome.detail
                and re.fullmatch(r"[a-z][a-z0-9_:.-]{0,100}", outcome.detail)
                and mask_secrets(outcome.detail.encode()) == outcome.detail.encode()
            ):
                log.info("system_stage %s", outcome.detail)
            for kind, content in outcome.outputs.items():
                (output_dir / file_name(kind.removesuffix(".json"))).write_bytes(content)
            return StageResult(
                head_sha=outcome.head_sha,
                error_kind=outcome.error_kind,
                block_reason=(
                    "library_tools_missing"
                    if outcome.detail and outcome.detail.startswith("library_check_tool_missing:")
                    else outcome.detail
                    if outcome.detail in OWNER_REASONS
                    else None
                ),
                model_called=False,
            )
        except (StageBlocked, ResolutionError, use.UseError) as error:
            code = error.reason if isinstance(error, StageBlocked) else error.code
            if code == "lease_lost":
                raise LeaseLost("lease_lost") from None
            reason = code if code.startswith("library_") else "library_" + code
            return StageResult(
                error_kind=ErrorKind.ENVIRONMENT_MISSING, block_reason=reason, model_called=False
            )
        except (DeliveryRejected, GitFailed):
            return StageResult(error_kind=ErrorKind.ARTIFACT_INVALID, model_called=False)
        except ReportRejected:
            log.info("system_stage ruleset_invalid")
            return StageResult(
                error_kind=ErrorKind.SECURITY_BLOCKED
                if "security" in outputs
                else ErrorKind.ENVIRONMENT_MISSING,
                model_called=False,
            )
