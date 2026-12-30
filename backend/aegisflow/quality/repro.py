"""Chứng minh một ca kiểm là lỗi tái hiện thật."""

import hashlib
from pathlib import PurePosixPath

from aegisflow.context.projection import mask_secrets
from aegisflow.contracts.artifacts import Repro
from aegisflow.contracts.base import Contract
from aegisflow.delivery.candidate import DeliveryRejected
from aegisflow.delivery.git import GitFailed, apply_patch, run_git
from aegisflow.delivery.scope import compare_trees
from aegisflow.quality.runner import SuiteReceipt


class ReproVerdict(Contract):
    accepted: bool
    reason: str | None


def is_test_path(path: str) -> bool:
    name = PurePosixPath(path).name
    if name in {"conftest.py", "__init__.py", "package.json", "pytest.ini"} or ".config." in name:
        return False
    if name.startswith("test_") and name.endswith(".py"):
        return True
    if name.endswith("_test.py"):
        return True
    suffixes = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts")
    if (".test." in name or ".spec." in name) and name.endswith(suffixes):
        return True
    return any(part in {"tests", "test", "__tests__"} for part in PurePosixPath(path).parts[:-1])


def repro_patch_problem(repo, base_sha: str, test_sha: str, *, test_file: str) -> str | None:
    report = compare_trees(repo, base_sha, test_sha, ())
    changed = {change.path for change in report.changes}
    if any(
        change.kind != "added"
        or change.old_mode is not None
        or change.new_mode != "100644"
        or not is_test_path(change.path)
        for change in report.changes
    ):
        return "scope_violation"
    if test_file not in changed:
        return "test_missing"
    return None


def prepend_output_tail(output_tail: str, lines: tuple[str, ...]) -> str:
    """Thêm dòng bằng chứng vào đầu tail, vẫn giữ giới hạn và che dữ liệu."""
    prefix = mask_secrets(("\n".join(lines) + "\n").encode()).decode("utf-8", "replace")
    tail = mask_secrets(output_tail.encode()).decode("utf-8", "replace")
    return (prefix + tail[: max(0, 2000 - len(prefix))])[:2000]


def refactor_patch_problem(repo, base_sha: str, patch: bytes, *, start_sha: str | None = None) -> bool:
    """Patch tính từ điểm bắt đầu của task, còn test cũ là test đã có ở base của request."""
    try:
        tree = apply_patch(repo, start_sha or base_sha, patch)
        changes = compare_trees(repo, base_sha, tree, ()).changes
        return any(is_test_path(change.path) and change.kind != "added" for change in changes)
    except (GitFailed, DeliveryRejected):
        return True


def prove_failure(receipt: SuiteReceipt, *, suite: str, test_id: str) -> ReproVerdict:
    if receipt.verify is None:
        return ReproVerdict(accepted=False, reason="environment_missing")
    suite_failures = tuple(code for name, code in receipt.failures if name == suite)
    if any(code in {"timeout", "oom", "killed"} for code in suite_failures):
        return ReproVerdict(accepted=False, reason="timeout")
    if any(code != "tests_failed" for code in suite_failures):
        return ReproVerdict(accepted=False, reason="not_run")
    report = next((items for name, items in receipt.cases if name == suite), None)
    case = next((item for item in report or () if item.id == test_id), None)
    if case is None or case.status == "skipped":
        return ReproVerdict(accepted=False, reason="not_run")
    if case.status == "passed":
        return ReproVerdict(accepted=False, reason="case_passed")
    if not case.assertion:
        return ReproVerdict(accepted=False, reason="not_assertion")
    if any(
        item.status == "failed"
        for name, items in receipt.cases
        for item in items
        if name != suite or item.id != test_id
    ):
        return ReproVerdict(accepted=False, reason="other_failed")
    if any(name != suite for name, _ in receipt.failures):
        return ReproVerdict(accepted=False, reason="other_failed")
    return ReproVerdict(accepted=True, reason=None)


def file_digests(repo, sha: str, paths: tuple[str, ...]) -> dict[str, str]:
    result = {}
    for path in paths:
        try:
            content = run_git(repo, "cat-file", "blob", f"{sha}:{path}")
        except GitFailed:
            raise DeliveryRejected("path_invalid") from None
        result[path] = hashlib.sha256(content).hexdigest()
    return result


def repro_patch_unchanged(
    repo, start_sha: str, patch: bytes, repro: Repro, *, work_sha: str | None = None
) -> bool:
    try:
        tree = apply_patch(repo, start_sha, patch)
        if file_digests(repo, tree, (repro.file,))[repro.file] != repro.test_sha256:
            return False
        changes = compare_trees(repo, work_sha or start_sha, tree, ()).changes
        return all(change.path != repro.file for change in changes)
    except (GitFailed, DeliveryRejected):
        return False
