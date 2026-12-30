"""Nội dung giả cho các artifact bàn giao."""

from aegisflow.contracts.artifacts import Tokens
from aegisflow.contracts.base import digest_of


def build_patch(row, version, base_sha, acceptance, registry, key):
    return "Simulated patch."


def build_repro(row, version, base_sha, acceptance, registry, key):
    return dict(
        test_id="test_bug",
        file="tests/test_bug.py",
        test_sha256="a" * 64,
        command="pytest",
        exit_code=1,
        failure_signature="assertion",
        output_tail="failed",
        failed_before_fix=True,
    )


def build_design_spec(row, version, base_sha, acceptance, registry, key):
    return "Simulated design specification."


def build_tokens(row, version, base_sha, acceptance, registry, key):
    empty = Tokens.model_validate(dict(used={}, proposed=[], digest="0" * 64))
    return dict(used={}, proposed=[], digest=digest_of(empty, {"digest"}))


def build_prototype(row, version, base_sha, acceptance, registry, key):
    return dict(
        mode="route",
        preview_urls=["http://localhost/preview"],
        states=["ready"],
        components=dict(reused=[], created=[]),
        preview_only_files=[],
        changes=[dict(path="web/view.tsx", task_key=key)],
        patch_sha256="a" * 64,
        snapshot_id=row.snapshot_id,
    )


def _screenshot():
    return dict(comparison_key="ready", path="shots/ready.png", sha256="a" * 64)


def build_design_check(row, version, base_sha, acceptance, registry, key):
    return dict(hardcoded_values=[], axe=[], console_errors=[], screenshots=[_screenshot()], passed=True)


def build_screenshots(row, version, base_sha, acceptance, registry, key):
    return "Simulated screenshots."


def build_diff(row, version, base_sha, acceptance, registry, key):
    return "Simulated diff."


def build_handoff(row, version, base_sha, acceptance, registry, key):
    return dict(
        task_key=key,
        changed_files=["README.md"],
        decisions=["Simulated change"],
        open_questions=[],
        tests_added=["test_works"],
    )


def build_verify(row, version, base_sha, acceptance, registry, key):
    return dict(
        scope="task" if row.task_key else "request",
        snapshot_id=row.snapshot_id,
        head_sha=row.head_sha,
        commands=[dict(cmd="simulated", exit_code=0, duration_s=1.0, output_tail="passed")],
        suites=[dict(id="unit", executed=1, passed=1, failed=0, skipped=0, test_ids=["test_works"])],
        passed=True,
    )


def build_browser_qa(row, version, base_sha, acceptance, registry, key):
    return dict(
        baseline_digest="a" * 64,
        routes=[
            dict(
                url="http://localhost/preview",
                console_errors=[],
                request_errors=[],
                axe=[],
                screenshot=_screenshot(),
            )
        ],
        visual_diff=[],
        criteria=[dict(id=c.id, result="pass", note="Simulated") for c in acceptance.criteria],
        passed=True,
    )


def build_security(row, version, base_sha, acceptance, registry, key):
    return dict(findings=[], llm_notes="No findings", passed=True)


def build_review(row, version, base_sha, acceptance, registry, key):
    return dict(verdict="approve", must_fix=[], follow_up=[])


def build_pr(row, version, base_sha, acceptance, registry, key):
    return dict(
        repo="owner/repo",
        branch="feature",
        base_sha=base_sha,
        head_sha=row.head_sha,
        evidence_digest=row.artifacts["evidence"].sha256,
        url="https://example.test/pr/1",
        number=1,
    )


def build_lessons(row, version, base_sha, acceptance, registry, key):
    return dict(lessons=[dict(text="Review evidence", scope="project", evidence=["verify"])], proposals=[])


BUILDERS = {
    name.removeprefix("build_"): value
    for name, value in tuple(globals().items())
    if name.startswith("build_")
}
