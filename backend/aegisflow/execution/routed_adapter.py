"""Chọn bộ thực thi và hoàn tất artifact bằng dữ kiện worker."""

import json
import logging
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import local
from typing import Any

from sqlalchemy import Engine, select

from aegisflow.api.blobs import BlobStore
from aegisflow.api.secret_filter import find_secrets
from aegisflow.context.config import ContextConfig
from aegisflow.context.manifests import record_outputs
from aegisflow.context.outputs import OutputRejected, Problem, check_draft, complete_output
from aegisflow.context.plan_names import PlanNames
from aegisflow.context.projection import mask_secrets
from aegisflow.context.skills import SelectedSkill, repo_skill_path, repo_skills
from aegisflow.context.source_tree import SourceTree
from aegisflow.contracts.artifacts import Acceptance, ArtifactError, Plan, Repro, parse_artifact
from aegisflow.contracts.entities import ErrorKind
from aegisflow.db import tables as t
from aegisflow.delivery.candidate import DeliveryRejected
from aegisflow.delivery.git import GitFailed, apply_patch
from aegisflow.design.errors import DesignRejected
from aegisflow.design.prototype import prototype_scope
from aegisflow.design.ui_config import UiConfig, load_ui
from aegisflow.execution.adapter import LastError, StageAdapter, StageInput, StageResult
from aegisflow.execution.base_capture_stage import run_base_capture_stage
from aegisflow.execution.output_facts import build_facts
from aegisflow.execution.packages import enforced
from aegisflow.execution.provided_baseline_stage import run_provided_baseline_stage
from aegisflow.execution.repro_stage import confirm_repro
from aegisflow.execution.review_source import load_review_source
from aegisflow.execution.stage_context import (
    StageBlocked,
    find_clone,
    lease_of,
    prepare_stage,
    write_context_pack,
)
from aegisflow.execution.system_stages import LIBRARY_REASONS, SystemStages, check_packages
from aegisflow.execution.task_source import _snapshot, load_task_source, queue_task_graph, tree_sha
from aegisflow.library import packages, use
from aegisflow.library.serve import StageLibrary
from aegisflow.orchestration.commit import LeaseLost
from aegisflow.orchestration.outputs import adapter_outputs, file_name
from aegisflow.orchestration.registry import Registry
from aegisflow.quality.errors import ReportRejected
from aegisflow.quality.repro import refactor_patch_problem, repro_patch_unchanged
from aegisflow.quality.scripts import load_scripts
from aegisflow.runtime.code_graph import query_many
from aegisflow.runtime.diff import DiffRejected, WorkDiff
from aegisflow.runtime.docker import Docker
from aegisflow.runtime.manifests import read as read_manifests
from aegisflow.runtime.sandbox import Grant, Snapshot
from aegisflow.runtime.submit import OutputBox
from aegisflow.runtime.workspace import collect_diff, prepare_workspace
from aegisflow.settings import Settings

log = logging.getLogger(__name__)
_UNFINISHED_TIMEOUT_S = 60  # giữ diff dở không được làm chậm việc chuyển CLI


class RoutedAdapter:
    def __init__(
        self,
        engine: Engine,
        settings: Settings,
        registry: Registry,
        config: ContextConfig,
        *,
        store: BlobStore,
        fake: StageAdapter,
        build: Callable[..., StageAdapter],
        builds: Mapping[str, Callable[..., StageAdapter]] | None = None,
        workspace: Callable[..., Snapshot] | None = None,
        diff: Callable[[Snapshot, Path, tuple[str, ...]], WorkDiff] | None = None,
        certified: frozenset[tuple[str, str]],
        system_stages: SystemStages | None = None,
        skill_roots: Mapping[str, Path] | None = None,
        window_tokens: int = 200_000,
        repro=confirm_repro,
        library: StageLibrary | None = None,
        code_map_query: Callable = query_many,
    ):
        self.engine, self.settings, self.registry, self.config = engine, settings, registry, config
        self.store = store
        self.fake, self.build = fake, build
        self.builds, self.workspace, self.diff = builds or {"claude": build}, workspace, diff
        self.certified, self.window_tokens = certified, window_tokens
        self.system_stages = system_stages
        self.skill_roots = skill_roots
        self.library = library
        self.repro = repro
        self.code_map_query = code_map_query
        self._selected = local()

    def with_settings(self, settings: Settings):
        from copy import copy

        from aegisflow.effective_settings import knowledge_for

        selected = copy(self)
        selected.settings = settings.model_copy(
            update={"knowledge": knowledge_for(settings, self.settings.knowledge)}
        )
        selected._selected = local()
        if self.system_stages is not None:
            selected.system_stages = copy(self.system_stages)
            selected.system_stages.settings = selected.settings
        return selected

    def _route(self, stage_input: StageInput) -> tuple[str, Path | None, frozenset[str]]:
        if self.settings.execution == "simulated":
            return "simulated", None, frozenset()
        stage = self.registry.stages[stage_input.stage_id]
        outputs = adapter_outputs(stage, stage_input.workflow, stage_input.design_choice)
        with self.engine.connect() as conn:
            clone = find_clone(conn, stage_input.project_id, stage_input.request_id, self.settings.data_dir)
        generated = stage.kind == "deterministic" and bool(outputs & {"plan", "diff"})
        if generated:
            return "generated", clone, outputs
        if clone is None:
            if self.system_stages is not None and outputs in (
                frozenset({"design_check", "screenshots"}),
                frozenset({"browser_qa", "screenshots"}),
            ):
                return "missing_machine", clone, outputs
            return "simulated", clone, outputs
        if "context_pack" in outputs:
            return "context", clone, outputs
        if self.system_stages is not None and self.system_stages.handles(outputs):
            return "system", clone, outputs
        return ("real" if stage.kind == "llm" else "simulated"), clone, outputs

    def executor(self, stage_input: StageInput) -> str:
        selected = self._route(stage_input)
        self._selected.route = (stage_input.attempt_id, selected)
        route, _, _ = selected
        return "machine" if route in ("generated", "context", "system", "missing_machine") else route

    def _ui_config(self, stage_input: StageInput) -> UiConfig | None:
        with self.engine.connect() as conn:
            binding = conn.scalar(
                select(t.repository_binding.c.id).where(
                    t.repository_binding.c.project_id == stage_input.project_id,
                    t.repository_binding.c.archived_at.is_(None),
                )
            )
        root = self.system_stages.root if self.system_stages is not None else None
        return load_ui(root, binding) if root is not None and binding else None

    def _prototype_files(self, stage_input: StageInput) -> tuple[str, ...]:
        plan = parse_artifact("plan", stage_input.artifacts["plan"].content)
        assert isinstance(plan, Plan)
        return prototype_scope(plan, self._ui_config(stage_input))

    def _plan_names(self, stage_input: StageInput) -> PlanNames | None:
        ui = self._ui_config(stage_input)
        with self.engine.connect() as conn:
            clone = find_clone(conn, stage_input.project_id, stage_input.request_id, self.settings.data_dir)
        existing = (
            packages.existing_packages(packages.manifests(SourceTree(clone, stage_input.base_sha)))
            if clone
            else set()
        )
        stacks = tuple(s.metadata for s in self.library.content.stacks) if self.library else ()
        return PlanNames(
            tuple(s.suite for s in load_scripts(self.system_stages.root)) if self.system_stages else None,
            tuple(ui.states) if ui is not None else None,
            frozenset(packages.known_packages(stacks)),
            frozenset(existing),
            packages.prompt_lines(stacks, existing),
        )

    def run(self, stage_input: StageInput, output_dir: Path, stop: Callable[[], bool]) -> StageResult:
        started = time.monotonic()
        selected = getattr(self._selected, "route", None)
        self._selected.route = None
        route, clone, outputs = (
            selected[1]
            if selected is not None and selected[0] == stage_input.attempt_id
            else self._route(stage_input)
        )
        stage = self.registry.stages[stage_input.stage_id]
        if route == "simulated":
            result = self.fake.run(stage_input, output_dir, stop)
            if stage.kind == "llm" and result.error_kind == ErrorKind.TIMEOUT and result.cause is None:
                return result.model_copy(update={"cause": LastError(code="timeout")})
            return result
        if route == "missing_machine" or (
            route == "generated" and (clone is None or self.system_stages is None)
        ):
            return StageResult(error_kind=ErrorKind.ENVIRONMENT_MISSING, model_called=False)
        assert clone is not None
        if route == "context":
            write_context_pack(clone, stage_input.base_sha, self.config, output_dir)
            return StageResult(model_called=False)
        if route == "generated":
            assert self.system_stages is not None
            return self.system_stages.generate(stage_input, output_dir, clone=clone)
        if route == "system":
            assert self.system_stages is not None
            return self.system_stages.run(stage_input, output_dir, stop, clone=clone, outputs=outputs)
        cli = (
            stage_input.route.cli
            if stage_input.route
            else stage_input.cli or (stage.cli.default if stage.cli else "")
        )
        builder = self.build if cli == "claude" else self.builds.get(cli)
        try:
            model = (
                stage_input.route.model
                if stage_input.route
                else self.settings.model_for(cli, stage.model_tier or "cheap")
            )
        except ValueError:
            return StageResult(error_kind=ErrorKind.AUTH, model_called=False)
        if builder is None:
            return StageResult(error_kind=ErrorKind.AUTH, model_called=False)
        try:
            source = (
                load_task_source(
                    self.engine, self.store, clone=clone, stage_input=stage_input, standalone=True
                )
                if "repro" in outputs and stage_input.task_key
                else load_task_source(self.engine, self.store, clone=clone, stage_input=stage_input)
                if stage_input.task_key
                else None
            )
            if (
                source is not None
                and outputs & {"diff", "repro"}
                and source.start_sha != stage_input.base_sha
            ):
                queue_task_graph(self.engine, stage_input, source.start_sha, clone)
            review = (
                load_review_source(self.engine, self.store, clone=clone, stage_input=stage_input)
                if stage_input.task_key is None and "review" in adapter_outputs(stage, stage_input.workflow)
                else None
            )
            prototype_files = self._prototype_files(stage_input) if "prototype" in outputs else ()
            plan_names = self._plan_names(stage_input) if "plan" in outputs else None
            context = prepare_stage(
                self.engine,
                clone=clone,
                config=self.config,
                registry=self.registry,
                stage_input=stage_input,
                certified=self.certified,
                cli=cli,
                window_tokens=self.window_tokens,
                source=source,
                review=review,
                knowledge=self.settings.knowledge == "on",
                library=self.library,
                writable_files=prototype_files,
                notes=plan_names.lines() if plan_names is not None else (),
                code_map_prompt=self.settings.code_map_prompt == "on",
                code_map_budget=self.settings.code_map_prompt_tokens,
                code_map_data_dir=self.settings.data_dir,
                code_map_install=getattr(getattr(self.system_stages, "docker", None), "install_id", None),
                code_map_stop=stop,
                code_map_query=self.code_map_query,
            )
        except StageBlocked as error:
            return StageResult(
                error_kind=ErrorKind.ENVIRONMENT_MISSING
                if error.reason in LIBRARY_REASONS
                else ErrorKind.ARTIFACT_INVALID,
                block_reason=error.reason if error.reason in LIBRARY_REASONS else None,
                model_called=False,
            )
        except (DeliveryRejected, GitFailed, DesignRejected, ReportRejected):
            return StageResult(error_kind=ErrorKind.ARTIFACT_INVALID, model_called=False)
        with TemporaryDirectory(prefix="aegisflow-stage-") as temporary:
            base = Path(temporary) / "base"
            base.mkdir()
            skills = self._skills(context.tree, context.manifest.skills, Path(temporary) / "skills")
            start_tree = (
                SourceTree(clone, review.head_sha)
                if review
                else SourceTree(clone, source.start_sha)
                if source
                else context.tree
            )
            work_tree = (
                SourceTree(clone, source.work_sha) if source and source.work_sha != source.start_sha else None
            )
            scope_violation = False
            no_change = False
            cause: LastError | None = None
            docker: Docker | None = None
            repro_grant: Grant | None = None
            active_snapshot: Snapshot | None = None
            plan = (
                Plan.model_validate_json(stage_input.artifacts["plan"].content)
                if "diff" in outputs and "plan" in stage_input.artifacts
                else None
            )
            enforce_packages = plan is not None and enforced(plan)
            package_tree = SourceTree(clone, stage_input.base_sha)
            package_base = packages.manifests(package_tree) if enforce_packages else {}
            stacks = tuple(s.metadata for s in self.library.content.stacks) if self.library else ()
            known = packages.known_packages(stacks)
            declared = (
                {(p.ecosystem, packages.normal(p.ecosystem, p.name)) for p in plan.outside_library}
                if plan
                else set()
            )

            def workspace(data: StageInput, grant: Grant) -> Snapshot:
                nonlocal docker, repro_grant, active_snapshot
                repro_grant = grant
                docker = Docker(grant.install_id)
                if self.workspace is not None:
                    active_snapshot = self.workspace(grant, start_tree, base, work=work_tree)
                    return active_snapshot
                snapshot, _ = prepare_workspace(docker, grant, start_tree, base, work=work_tree)
                active_snapshot = snapshot
                return snapshot

            allowed = context.task.allowed_files if context.task else prototype_files

            def work_diff(snapshot: Snapshot, **limits: float) -> WorkDiff:
                if self.diff is not None:
                    return self.diff(snapshot, base, allowed)
                assert docker is not None
                return collect_diff(docker, snapshot, base, allowed_files=allowed, **limits)

            def package_check(work: WorkDiff) -> None:
                if not enforce_packages:
                    return
                revision = apply_patch(clone, start_tree.sha, work.patch)
                result = packages.result_manifests(package_tree, revision)
                added = packages.undeclared_packages(package_base, result, known, declared)
                if added:
                    raise packages.PackageRejected(
                        "package_undeclared", tuple(f"{name} in {path}" for name, path in added)
                    )

            def submission_check(name: str, draft: object) -> None:
                if name == "system_design" or name == "plan" and "system_design" in stage_input.artifacts:
                    facts = build_facts(
                        name,
                        draft,
                        stage_input=stage_input,
                        acceptance=context.acceptance,
                        config=self.config,
                        registry=self.registry,
                        stack=context.pack.stack,
                        repo_skills=repo_skills(context.tree).items,
                        cli=stage_input.cli or context.manifest.cli or "claude",
                        tree=context.tree,
                        library=self.library.content if self.library is not None else None,
                    )
                    check_draft(name, json.dumps(draft, ensure_ascii=False), facts)
                if plan_names is not None:
                    plan_names.check(name, draft)
                if enforce_packages and active_snapshot is not None:
                    try:
                        if self.diff is not None:
                            package_check(work_diff(active_snapshot))
                        else:
                            assert docker is not None
                            after = packages.readable_snapshot(
                                package_tree,
                                package_base,
                                read_manifests(docker, active_snapshot),
                            )
                            added = packages.undeclared_packages(package_base, after, known, declared)
                            if added:
                                raise packages.PackageRejected(
                                    "package_undeclared",
                                    tuple(f"{package} in {path}" for package, path in added),
                                )
                    except packages.PackageRejected as error:
                        raise OutputRejected(
                            tuple(Problem(path, error.code) for path in error.paths)
                            or (Problem("", error.code),)
                        ) from None

            def out_of_scope(work: WorkDiff) -> bool:
                return bool(work.outside) or (
                    stage_input.workflow == "refactor"
                    and "diff" in outputs
                    and refactor_patch_problem(
                        clone,
                        stage_input.base_sha,
                        work.patch,
                        start_sha=source.start_sha if source is not None else None,
                    )
                )

            def repro_changed(data: StageInput, work: WorkDiff) -> bool:
                if "repro" not in data.artifacts or "diff" not in context.computed or source is None:
                    return False
                locked = Repro.model_validate_json(data.artifacts["repro"].content)
                return not repro_patch_unchanged(
                    clone, source.start_sha, work.patch, locked, work_sha=source.work_sha
                )

            def unfinished(data: StageInput, snapshot: Snapshot, kind: ErrorKind) -> bytes | None:
                """Giữ phần làm dở của lượt bị ngắt; mọi lỗi chỉ để lại mã và số đếm."""
                late = (
                    stage.budget is not None and time.monotonic() - started >= stage.budget.max_minutes * 60
                )
                if not context.computed or (kind not in (ErrorKind.QUOTA, ErrorKind.TIMEOUT) and not late):
                    return None
                files = 0
                try:
                    work = work_diff(snapshot, timeout=_UNFINISHED_TIMEOUT_S)
                    files = len(work.changed_files)
                    package_check(work)
                    if out_of_scope(work) or repro_changed(data, work):
                        code = "scope_violation"
                    elif find_secrets(work.patch):
                        code = "secret_suspected"
                    elif not work.patch or (source is not None and work.patch == source.seed):
                        code = "no_change"
                    else:
                        log.info("unfinished_diff kept files=%d", files)
                        return work.patch
                except Exception as error:
                    code = getattr(error, "code", None) or type(error).__name__
                log.warning("unfinished_diff dropped code=%s files=%d", code, files)
                return None

            def collect(data: StageInput, snapshot: Snapshot, output: Path, box: OutputBox | None) -> None:
                nonlocal scope_violation, no_change, cause
                if box is None or box.missing():
                    cause = LastError(
                        code="output_missing",
                        items=tuple(name[:200] for name in box.missing()[:20]) if box else (),
                    )
                    raise ArtifactError("artifact_invalid")
                drafts = box.drafts()
                work = None
                kind = None
                try:
                    if context.computed or drafts.keys() & {"handoff", "repro", "prototype"}:
                        work = work_diff(snapshot)
                        if out_of_scope(work):
                            scope_violation = True
                            cause = LastError(
                                code="scope_violation",
                                items=tuple(
                                    mask_secrets(p.encode()).decode()[:200] for p in sorted(work.outside)[:20]
                                ),
                            )
                            raise ArtifactError("scope_violation")
                        package_check(work)
                        if (
                            "diff" in outputs
                            and data.feedback
                            and source is not None
                            and source.seed is not None
                            and not source.seed_dropped
                            and tree_sha(clone, apply_patch(clone, source.start_sha, work.patch))
                            == tree_sha(clone, source.work_sha)
                        ):
                            no_change = True
                            cause = LastError(
                                code="no_change", items=(f"omitted_files={work.omitted_files}",)
                            )
                            raise ArtifactError("no_change")
                        if repro_changed(data, work):
                            cause = LastError(code="repro_changed")
                            scope_violation = True
                            raise ArtifactError("scope_violation")
                        if context.computed and not work.patch:
                            no_change = True
                            cause = LastError(
                                code="no_change", items=(f"omitted_files={work.omitted_files}",)
                            )
                            raise ArtifactError("no_change")
                    completed: dict[str, bytes] = {}
                    acceptance = context.acceptance
                    repository_skills = repo_skills(context.tree).items
                    for kind in sorted(drafts, key=lambda name: (name != "acceptance", name)):
                        facts = build_facts(
                            kind,
                            drafts[kind],
                            stage_input=data,
                            acceptance=acceptance,
                            config=self.config,
                            registry=self.registry,
                            stack=context.pack.stack,
                            tree=context.tree,
                            repo_skills=repository_skills,
                            cli=context.manifest.cli or "claude",
                            library=self.library.content if self.library is not None else None,
                            work_diff=work,
                            baseline_digest=(
                                data.artifacts["baseline"].sha256 if "baseline" in data.artifacts else None
                            ),
                        )
                        completed[kind] = complete_output(kind, drafts[kind], facts)
                        if kind == "acceptance":
                            parsed = parse_artifact(kind, completed[kind])
                            assert isinstance(parsed, Acceptance)
                            acceptance = parsed
                    for kind in context.computed:
                        assert work is not None
                        completed[kind] = work.patch
                except packages.PackageRejected as error:
                    cause = LastError(code=error.code, items=error.paths)
                    raise
                except OutputRejected as error:
                    problem = None
                    if kind in ("system_design", "system_design_review") or (
                        kind == "plan" and "system_design" in stage_input.artifacts
                    ):
                        problem = error.problems[0] if error.problems else None
                        cause = LastError(
                            code=problem.code if problem else "artifact_invalid",
                            items=(f"{kind}.{problem.path}"[:200],)
                            if problem
                            else ((kind[:200],) if kind else ()),
                        )
                    else:
                        cause = LastError(code="artifact_invalid", items=(kind[:200],) if kind else ())
                    raise ArtifactError(problem.code if problem else "artifact_invalid") from None
                except DiffRejected as error:
                    cause = LastError(
                        code="diff_" + error.code if error.path is not None else "artifact_invalid",
                        items=(mask_secrets(error.path.encode()).decode()[:200],)
                        if error.path is not None
                        else (),
                    )
                    raise ArtifactError("artifact_invalid") from None
                for kind, content in completed.items():
                    (output / file_name(kind)).write_bytes(content)

            def on_outputs(data: StageInput, items: tuple[tuple[str, int], ...]) -> None:
                with self.engine.begin() as conn:
                    record_outputs(conn, data.project_id, data.attempt_id, items)

            send_error: use.UseError | None = None

            def prompt(_: StageInput) -> str:
                nonlocal send_error
                if context.library:
                    try:
                        with self.engine.begin() as conn:
                            use.verify_live(conn, lease_of(stage_input))
                    except use.UseError as error:
                        # CliAdapter dọn tài nguyên và có thể bắt lỗi này trước khi trả về.
                        send_error = error
                        raise
                return context.packet.text

            adapter = builder(
                **({"account_id": stage_input.route.account_id} if stage_input.route else {}),
                prompt=prompt,
                workspace=workspace,
                collect=collect,
                model=model,
                allow_write=review is None and context.manifest.write == "isolated_copy",
                skills=skills,
                outputs=lambda _: OutputBox(context.submit, submission_check),
                on_outputs=on_outputs,
                unfinished=unfinished,
                **({"code_map": context.code_map} if context.code_map is not None else {}),
            )
            try:
                result = adapter.run(stage_input, output_dir, stop)
            except use.UseError:
                if send_error is None:
                    raise
                result = StageResult(model_called=False)
            if send_error is not None:
                if send_error.code == "lease_lost":
                    raise LeaseLost("lease_lost")
                reason = (
                    send_error.code if send_error.code == "library_revoked" else "library_" + send_error.code
                )
                return StageResult(
                    error_kind=ErrorKind.ENVIRONMENT_MISSING, block_reason=reason, model_called=False
                )
            workflow = self.registry.workflows[stage_input.workflow]
            if (
                not no_change
                and not scope_violation
                and result.error_kind is None
                and self.system_stages is not None
                and stage_input.touches_ui
                and stage_input.stage_id in workflow.planning
                and (output_dir / file_name("plan")).is_file()
            ):
                system = self.system_stages
                with self.engine.connect() as conn:
                    provided = conn.scalar(
                        select(t.request.c.has_approved_baseline).where(
                            t.request.c.project_id == stage_input.project_id,
                            t.request.c.id == stage_input.request_id,
                        )
                    )
                if not workflow.baseline_from_base and provided:
                    capture_result = run_provided_baseline_stage(
                        self.engine,
                        self.store,
                        self.settings,
                        root=system.root,
                        docker=system.docker,
                        stage_input=stage_input,
                        output_dir=output_dir,
                        clone=clone,
                        registry=self.registry,
                        context_config=self.config,
                    )
                    result = result.model_copy(update={"error_kind": capture_result})
                if workflow.baseline_from_base:
                    budget = self.registry.stages[stage_input.stage_id].budget
                    capture_result = run_base_capture_stage(
                        self.engine,
                        self.store,
                        self.settings,
                        root=system.root,
                        docker=system.docker,
                        stage_input=stage_input,
                        output_dir=output_dir,
                        stop=stop,
                        clone=clone,
                        registry=self.registry,
                        context_config=self.config,
                        deadline_s=min(
                            600.0,
                            max(0.0, float(budget.max_minutes * 60) - (time.monotonic() - started))
                            if budget is not None
                            else max(0.0, 900.0 - (time.monotonic() - started)),
                        ),
                    )
                    result = result.model_copy(update={"error_kind": capture_result})
            if cause is not None and cause.code in {
                "package_undeclared",
                "manifest_invalid",
                "manifest_limit",
            }:
                return result.model_copy(update={"error_kind": ErrorKind.ARTIFACT_INVALID, "cause": cause})
            if no_change:
                log.info("routed_stage no_change")
                return result.model_copy(update={"error_kind": ErrorKind.NO_CHANGE, "cause": cause})
            if "repro" in outputs and result.error_kind is None and not scope_violation:
                blocked: list[str] = []
                try:
                    if docker is None or repro_grant is None or self.system_stages is None:
                        error = ErrorKind.ENVIRONMENT_MISSING
                        for kind in ("patch", "repro"):
                            (output_dir / file_name(kind)).unlink(missing_ok=True)
                    else:
                        plan = _snapshot(self.engine, stage_input)[0]
                        error = self.repro(
                            docker=docker,
                            clone=clone,
                            stage_input=stage_input,
                            plan=plan,
                            scripts=load_scripts(self.system_stages.root),
                            grant=repro_grant,
                            output_dir=output_dir,
                            stop=stop,
                            on_blocked=blocked.append,
                            **check_packages(
                                self.settings,
                                stage_input.attempt_id,
                                stop,
                                fresh=stage_input.fresh_environment,
                            ),
                        )
                except (DeliveryRejected, ReportRejected):
                    for kind in ("patch", "repro"):
                        (output_dir / file_name(kind)).unlink(missing_ok=True)
                    error = ErrorKind.ENVIRONMENT_MISSING
                update: dict[str, Any] = {"error_kind": error}
                if blocked:
                    update["block_reason"] = blocked[0]
                result = result.model_copy(update=update)
            if scope_violation:
                result = result.model_copy(update={"error_kind": ErrorKind.SCOPE_VIOLATION})
            if result.error_kind is not None:
                result = result.model_copy(
                    update={
                        "cause": cause
                        or result.cause
                        or (LastError(code="timeout") if result.error_kind == ErrorKind.TIMEOUT else None)
                    }
                )
            return result

    def _skills(
        self, tree: SourceTree, selected: tuple[SelectedSkill, ...], root: Path
    ) -> Mapping[str, tuple[Path, str]]:
        directories = {}
        configured = {skill.id: skill for skill in self.config.skills}
        roots = self.skill_roots if self.skill_roots is not None else self.settings.parsed_skill_roots()
        for skill in selected:
            if skill.source == "repository":
                directory = root / skill.id
                directory.mkdir(parents=True)
                prefix = repo_skill_path(skill.folder, skill.id)
                for entry in tree.paths():
                    if entry.path.startswith(prefix):
                        target = directory / entry.path.removeprefix(prefix)
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_bytes(tree.read(entry.path, max_bytes=5 * 1024 * 1024))
            else:
                source = configured[skill.id].source
                directory = roots[source.root] / source.path
            directories[skill.id] = (directory, skill.sha256)
        return directories
