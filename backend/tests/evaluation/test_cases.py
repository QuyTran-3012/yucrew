from pathlib import Path

import pytest

from aegisflow.evaluation.cases import (
    CaseError,
    check_index,
    load_cases,
    load_oracle,
    public_view,
    register_case,
    release_case,
)


def make_case(root: Path) -> None:
    case = root / "evals/cases/example/1"
    case.mkdir(parents=True)
    (case / "case.yaml").write_text(
        'id: example\nversion: "1"\nstage: intake\nevidence_kind: contract\n'
        "split: holdout\ndescription: Private description\ncategory: accept\nfixtures: [input.json]\n"
    )
    (case / "input.json").write_text("{}")
    oracle = root / "evals/oracles/example"
    oracle.mkdir(parents=True)
    (oracle / "1.yaml").write_text("outcome: accepted\n")


def test_release_detects_oracle_changes_and_hides_holdout(tmp_path: Path) -> None:
    make_case(tmp_path)
    release_case(tmp_path, "example", "1")
    case = load_cases(tmp_path).cases[0]
    assert public_view(case) == {
        "id": "example",
        "version": "1",
        "digest": case.digest,
        "split": "holdout",
        "evidence_kind": "contract",
    }
    assert "accepted" not in repr(case)
    assert load_oracle(case).outcome == "accepted"
    (tmp_path / "evals/oracles/example/1.yaml").write_text("outcome: rejected\ncode: invalid\nplace: input\n")
    assert check_index(tmp_path) == ("changed_version: example/1",)
    with pytest.raises(CaseError):
        release_case(tmp_path, "example", "1")


def test_rejects_symlink_and_duplicate_yaml(tmp_path: Path) -> None:
    make_case(tmp_path)
    path = tmp_path / "evals/cases/example/1/input.json"
    path.unlink()
    path.symlink_to(tmp_path / "outside")
    with pytest.raises(CaseError):
        register_case(tmp_path, "example", "1")
    path.unlink()
    path.write_text("{}")
    with (tmp_path / "evals/cases/example/1/case.yaml").open("a") as stream:
        stream.write("split: train\n")
    with pytest.raises(CaseError):
        register_case(tmp_path, "example", "1")


def test_index_reports_missing_unreleased_and_orphan(tmp_path: Path) -> None:
    make_case(tmp_path)
    release_case(tmp_path, "example", "1")
    case_dir = tmp_path / "evals/cases/example/1"
    case_dir.rename(case_dir.parent / "2")
    assert check_index(tmp_path) == (
        "missing_version: example/1",
        "orphan_oracle: example/1",
        "unreleased_version: example/2",
    )


def test_oracle_repr_does_not_disclose_answers(tmp_path: Path) -> None:
    make_case(tmp_path)
    oracle_path = tmp_path / "evals/oracles/example/1.yaml"
    oracle_path.write_text("outcome: rejected\ncode: private-code\nplace: private-place\n")
    oracle = load_oracle(register_case(tmp_path, "example", "1"))
    assert "private-code" not in repr(oracle)
    assert "private-place" not in repr(oracle)
    assert "rejected" not in repr(oracle)


def test_score_uses_oracle_fields() -> None:
    from aegisflow.evaluation.cases import ContractResult, Oracle, score_case

    result = ContractResult(outcome="rejected", code="invalid", place="artifact")
    assert score_case(result, Oracle(outcome="rejected", code="invalid", place="artifact")).passed
    assert not score_case(result, Oracle(outcome="rejected", code="other", place="artifact")).passed
    assert not score_case(result, Oracle(outcome="accepted")).passed


def test_unlisted_file_is_rejected(tmp_path: Path) -> None:
    make_case(tmp_path)
    release_case(tmp_path, "example", "1")
    (tmp_path / "evals/cases/example/1/extra.json").write_text("{}")
    assert check_index(tmp_path) == ("unlisted_file: example/1",)


@pytest.mark.parametrize("field", ["code", "place"])
def test_accepted_oracle_rejects_partial_error(tmp_path: Path, field: str) -> None:
    make_case(tmp_path)
    (tmp_path / "evals/oracles/example/1.yaml").write_text(f"outcome: accepted\n{field}: value\n")
    with pytest.raises(CaseError):
        register_case(tmp_path, "example", "1")


def test_train_public_view_includes_description_and_target(tmp_path: Path) -> None:
    make_case(tmp_path)
    path = tmp_path / "evals/cases/example/1/case.yaml"
    path.write_text(path.read_text().replace("holdout", "train"))
    case = register_case(tmp_path, "example", "1")
    view = public_view(case)
    assert view["stage"] == "intake"
    assert view["scope"] is None
    assert view["category"] == "accept"
    assert view["description"] == "Private description"
