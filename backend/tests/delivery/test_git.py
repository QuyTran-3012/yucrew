from datetime import UTC, datetime

from aegisflow.delivery.git import apply_patch, commit_tree, diff_trees, run_git
from aegisflow.runtime.diff import compute_diff
from tests.delivery.test_candidate import repo as candidate_repo  # noqa: F401


def test_diff_recreates_candidate_after_two_changes(candidate_repo):  # noqa: F811
    bare, base, before, after = candidate_repo
    (after / "old").write_text("first\n")
    first_patch = compute_diff(before, after, allowed_files=("**",)).patch
    first_tree = apply_patch(bare, base, first_patch)
    first = commit_tree(bare, first_tree, base, message="first", at=datetime(2026, 1, 1, tzinfo=UTC))
    (before / "old").write_text("first\n")
    (after / "old").write_text("second\n")
    second_patch = compute_diff(before, after, allowed_files=("**",)).patch
    final_tree = apply_patch(bare, first, second_patch)
    final = commit_tree(bare, final_tree, first, message="second", at=datetime(2026, 1, 1, tzinfo=UTC))
    patch = diff_trees(bare, base, final)
    assert apply_patch(bare, base, patch) == final_tree
    assert run_git(bare, "rev-parse", final + "^{tree}").decode().strip() == final_tree
