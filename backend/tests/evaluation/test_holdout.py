import logging
import os
import shutil
import subprocess
import sys
import traceback
import uuid
from pathlib import Path

import pytest
import yaml

from aegisflow.evaluation.cases import (
    CaseError,
    check_index,
    load_cases,
    load_oracle,
    public_view,
    register_case,
)

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def corpus(tmp_path: Path):
    shutil.copytree(ROOT / "evals", tmp_path / "evals")
    cases = load_cases(tmp_path).cases
    holdout = next(c for c in cases if c.case.split == "holdout")
    case = holdout.case
    directory = tmp_path / "evals/cases" / case.id / case.version
    case_path = directory / "case.yaml"
    oracle_path = tmp_path / "evals/oracles" / case.id / (case.version + ".yaml")
    markers = tuple("marker" + uuid.uuid4().hex for _ in range(4))
    obj = yaml.safe_load(case_path.read_text())
    obj["description"] = markers[0]
    obj["fixtures"].append(markers[3] + ".txt")
    case_path.write_text(yaml.safe_dump(obj))
    (directory / (markers[3] + ".txt")).write_text(markers[2])
    oracle_path.write_text(yaml.safe_dump({"outcome": "rejected", "code": markers[1], "place": markers[1]}))
    version = register_case(tmp_path, case.id, case.version)
    index_path = tmp_path / "evals/index.yaml"
    index = yaml.safe_load(index_path.read_text())
    for entry in index["cases"]:
        if (entry["id"], entry["version"]) == (case.id, case.version):
            entry["digest"] = version.digest
    index_path.write_text(yaml.safe_dump(index))
    return tmp_path, version, markers, case_path, oracle_path, directory / (markers[3] + ".txt")


def clean(text: str, markers: tuple[str, ...]) -> bool:
    return all(marker not in text for marker in markers)


def verify_safe(text: str, markers: tuple[str, ...]) -> None:
    if not clean(text, markers):
        raise AssertionError("holdout_leak")


def test_public_view_and_train_oracles(corpus):
    root, case, markers, *_ = corpus
    view = public_view(case)
    assert set(view) == {"id", "version", "digest", "split", "evidence_kind"}
    verify_safe(str(view), markers)
    for item in load_cases(root).cases:
        if item.case.split == "train":
            oracle = load_oracle(item)
            assert not ({"oracle", "code", "place", "facts"} & public_view(item).keys())
            assert oracle is not None


def test_train_oracle_values_are_not_public(corpus):
    root, _, _, *_ = corpus
    train = next(item for item in load_cases(root).cases if item.case.split == "train")
    marker = "marker" + uuid.uuid4().hex
    path = root / "evals/oracles" / train.case.id / (train.case.version + ".yaml")
    path.write_text(yaml.safe_dump({"outcome": "rejected", "code": marker, "place": marker}))
    version = register_case(root, train.case.id, train.case.version)
    verify_safe(str(public_view(version)), (marker,))


def test_released_holdout_fields_are_not_public():
    for item in load_cases(ROOT).cases:
        if item.case.split != "holdout":
            continue
        case = item.case
        oracle = load_oracle(item)
        directory = ROOT / "evals/cases" / case.id / case.version
        contents = [case.description, case.category, case.stage, oracle.code, oracle.place]
        contents.extend((directory / fixture).read_text() for fixture in case.fixtures)
        values = tuple(public_view(item).values())
        assert all(value not in values for value in contents if value is not None)


def test_repr_and_logging(corpus, caplog):
    _, case, markers, *_ = corpus
    with caplog.at_level(logging.WARNING):
        for value in (case, [case]):
            verify_safe(repr(value), markers)
            verify_safe(str(value), markers)
            logging.warning("%s %r", value, value)
    verify_safe(caplog.text, markers)


@pytest.mark.parametrize("damage", ["case_yaml", "oracle_yaml", "missing", "digest", "symlink", "large"])
def test_damaged_case_errors_and_cli_are_safe(corpus, damage):
    root, case, markers, case_path, oracle_path, fixture = corpus
    if damage == "case_yaml":
        case_path.write_text("description: [" + markers[0])
    elif damage == "oracle_yaml":
        oracle_path.write_text("code: [" + markers[1])
    elif damage == "missing":
        fixture.unlink()
    elif damage == "digest":
        fixture.write_text(markers[2] + " changed")
    elif damage == "symlink":
        fixture.unlink()
        fixture.symlink_to(oracle_path)
    else:
        fixture.write_text(markers[2] * 40000)
    if damage == "digest":
        assert check_index(root)
        with pytest.raises(CaseError) as caught:
            load_cases(root)
    else:
        with pytest.raises(CaseError) as caught:
            register_case(root, case.case.id, case.case.version)
    error = caught.value
    verify_safe(str(error) + repr(error) + "".join(traceback.format_exception(error)), markers)
    env = os.environ | {"PYTHONPATH": str(ROOT / "backend")}
    for args in (["--check"], ["--release", case.case.id, case.case.version]):
        if args[0] == "--release" and damage != "digest":
            index_path = root / "evals/index.yaml"
            index = yaml.safe_load(index_path.read_text())
            index["cases"] = [
                entry
                for entry in index["cases"]
                if (entry["id"], entry["version"]) != (case.case.id, case.case.version)
            ]
            index_path.write_text(yaml.safe_dump(index))
        result = subprocess.run(
            [sys.executable, "-m", "aegisflow.evaluation.cases", *args],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        assert result.returncode != 0
        verify_safe(result.stdout + result.stderr, markers)


@pytest.mark.parametrize("stage", ["intake", "implement", "review"])
@pytest.mark.parametrize(
    "marker_index",
    [
        0,
        1,
        2,
        pytest.param(
            3,
            marks=pytest.mark.xfail(
                strict=True,
                raises=AssertionError,
                reason="Danh sách đường dẫn của repo đích có cả tên file trong evals/",
            ),
        ),
    ],
)
def test_repository_holdout_never_enters_prompt(tmp_path: Path, stage: str, marker_index: int):
    from aegisflow.context.compiler import compile_prompt
    from aegisflow.context.pack import build_pack
    from aegisflow.context.resolver import resolve
    from aegisflow.context.slicing import slice_pack
    from aegisflow.context.source_tree import SourceTree
    from aegisflow.context.sources import collect
    from tests.context.test_compiler import BASE, SHA, full_input
    from tests.context.test_resolver import _config_and_registry

    markers = tuple("marker" + uuid.uuid4().hex for _ in range(4))
    fixture = "evals/cases/example/1/" + markers[3] + ".txt"
    files = {
        "AGENTS.md": "Quy tắc chung.\n",
        "evals/oracles/example/1.yaml": markers[0] + "\n",
        "evals/cases/example/1/case.yaml": "description: " + markers[1] + "\n",
        fixture: markers[2],
    }
    env = os.environ | {
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
    }

    def git(*args: str) -> str:
        result = subprocess.run(
            ["git", "-c", "core.hooksPath=/dev/null", *args],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            check=True,
            timeout=10,
        )
        return result.stdout.decode().strip()

    git("init", "-q")
    for name, content in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    git("add", "-A")
    git("commit", "-qm", "test")
    tree = SourceTree(tmp_path, git("rev-parse", "HEAD"))
    tree.paths()
    tree.sha = BASE
    pack = build_pack(tree, SHA)
    sources = collect(tree, ("**",), stage)
    registry, config = _config_and_registry()
    _, _, _, inputs = full_input(stage)
    manifest = resolve(
        stage,
        registry,
        config,
        pack,
        sources,
        inputs.task,
        request_tags=frozenset(),
        repo_skills=(),
        certified=frozenset({("claude", "read"), ("claude", "edit")}),
    )
    sliced = slice_pack(pack, tree, ("**",))
    packet = compile_prompt(
        manifest, sources, inputs.model_copy(update={"pack": pack, "slice": sliced}), window_tokens=100_000
    )
    verify_safe(packet.text, (markers[marker_index],))
