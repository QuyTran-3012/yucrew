"""Nội dung artifact giả."""

from sqlalchemy import Row

from aegisflow.contracts.artifacts import (
    Acceptance,
    ContextPack,
    Criterion,
    DesignDecision,
    DesignReview,
    DesignSystem,
    Plan,
    PlanTask,
    Stack,
    SystemDesign,
    TaskUi,
    TestCheck,
    digest_of,
    validate_plan,
)
from aegisflow.contracts.entities import Scope
from aegisflow.execution.adapter import StageInput
from aegisflow.execution.output_facts import PRODUCERS
from aegisflow.orchestration.registry import Registry


def _acceptance() -> Acceptance:
    return Acceptance(
        criteria=(
            Criterion(
                id="AC-1",
                text="The simulated check passes.",
                how_to_check="test",
                required=True,
                expected="The test is executed and passes.",
                producer=PRODUCERS["test"],
                scope=Scope.REQUEST,
                check_revision=1,
                evidence_source=PRODUCERS["test"],
                test=TestCheck(suite="unit", test_id="test_works"),
            ),
        )
    )


def _context(base_sha: str, registry: Registry) -> ContextPack:
    return ContextPack(
        base_sha=base_sha,
        summary="Simulated repository context.",
        tree=(),
        symbols={},
        commands={},
        rule_sources=(),
        size_bytes=0,
        config_digest=registry.digest,
        extractor_version="fake-1",
        design_system=DesignSystem(token_sources=(), tokens={}, components=(), preview_mode="static_html"),
        stack=Stack(lang=(), framework=(), ui=(), db=(), test=(), signals=()),
    )


def _plan(
    request_row: Row | StageInput,
    version: int,
    base_sha: str,
    acceptance: Acceptance,
    registry: Registry,
    key: str,
    tasks: dict[str, tuple[str, ...]] | None = None,
) -> Plan:
    design = (
        SystemDesign.model_validate_json(request_row.artifacts["system_design"].content)
        if isinstance(request_row, StageInput) and "system_design" in request_row.artifacts
        else None
    )
    ui = (
        TaskUi(routes=("/",), states=("default",), new_components=(), preview_files=())
        if request_row.touches_ui
        else None
    )
    task_graph = tasks or {key: ()}
    design_owner = next(iter(task_graph))
    draft = Plan(
        version=version,
        digest="0" * 64,
        base_sha=base_sha,
        workflow=request_row.workflow,
        acceptance_digest=digest_of(acceptance),
        config_digest=registry.digest,
        tasks=tuple(
            PlanTask(
                key=key,
                title=request_row.title,
                goal=request_row.title,
                allowed_files=("README.md", "docs/architecture/decision.md")
                if design is not None and key == design_owner
                else ("README.md",),
                depends_on=dependencies,
                tests=("test_works",),
                criteria=tuple(criterion.id for criterion in acceptance.criteria),
                touches_ui=request_row.touches_ui,
                touches_backend=request_row.touches_backend,
                risk="low",
                ui=ui,
                skills=(),
                design_refs=("simulated-choice",) if design is not None and key == design_owner else (),
            )
            for key, dependencies in task_graph.items()
        ),
        required_suites=("unit",),
        missing_skills=(),
        design_digest=digest_of(design) if design is not None else None,
    )
    return draft.model_copy(update={"digest": digest_of(draft, {"digest"})})


def build_context(row, version, base_sha, acceptance, registry, key):
    return _context(base_sha, registry).model_dump(mode="json")


def build_requirements(row, version, base_sha, acceptance, registry, key):
    return f"{row.title}\n{row.description or ''}".strip()


def build_acceptance(row, version, base_sha, acceptance, registry, key):
    return acceptance.model_dump(mode="json")


def build_plan(row, version, base_sha, acceptance, registry, key):
    value = _plan(row, version, base_sha, acceptance, registry, key)
    design = (
        SystemDesign.model_validate_json(row.artifacts["system_design"].content)
        if isinstance(row, StageInput) and "system_design" in row.artifacts
        else None
    )
    validate_plan(value, acceptance, design)
    return value.model_dump(mode="json")


def build_markdown(row, version, base_sha, acceptance, registry, key):
    return f"Simulated plan version {version}."


def build_design_review(row, version, base_sha, acceptance, registry, key):
    design = (
        SystemDesign.model_validate_json(row.artifacts["system_design"].content)
        if isinstance(row, StageInput) and "system_design" in row.artifacts
        else SystemDesign.model_validate(
            BUILDERS["system_design"](row, version, base_sha, acceptance, registry, key)
        )
    )
    return DesignReview(
        findings=(), design_digest=digest_of(design), same_cli=getattr(row, "cli", None) == design.designer
    ).model_dump(mode="json")


BUILDERS = {
    "intake_facts": lambda row, version, base_sha, acceptance, registry, key: {
        "changes_data": False,
        "changes_api": False,
        "large": False,
        "reason": "Simulated request",
    },
    "system_design": lambda row, version, base_sha, acceptance, registry, key: SystemDesign(
        scope=getattr(row, "design_scope", None) or "delta",
        designer=getattr(row, "cli", None) or "simulated",
        stack=(),
        components=(),
        connections=(),
        data=(),
        api=(),
        layout=(),
        decisions=(
            DesignDecision(
                id="simulated-choice",
                choice="Use the existing stack.",
                alternatives="Add no new dependencies.",
                reason="The simulated design follows the supplied scope.",
            ),
        ),
        assumptions=(),
    ).model_dump(mode="json"),
    "system_design_review": build_design_review,
    "context_pack": build_context,
    "requirements": build_requirements,
    "acceptance": build_acceptance,
    "plan": build_plan,
    "plan_md": build_markdown,
}
