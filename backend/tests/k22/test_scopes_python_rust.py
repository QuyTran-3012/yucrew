from pathlib import Path

import pytest

from aegisflow.library.scopes import propose_scopes
from tests.k22.test_c04 import stacks, tree


def library():
    base = stacks()[0]
    return stacks() + tuple(
        base.model_copy(
            update={"id": name, "detect_packages": packages, "requires": (), "supports": {name: "1"}}
        )
        for name, packages in (("python", ()), ("fastapi", ("fastapi",)), ("rust", ()))
    )


def entry(tmp_path: Path, files: dict[str, object], name: str):
    return next(e for e in propose_scopes(tree(tmp_path, files), library()).entries if e.stack_id == name)


@pytest.mark.parametrize(
    ("lock", "reason"),
    [
        ("package = []", "package_missing"),
        ('package = "bad"', "unreadable_lock"),
        (
            '[[package]]\nname="fastapi"\nversion="1.0"\n[[package]]\nname="fastapi"\nversion="2.0"',
            "ambiguous_version",
        ),
        ('[[package]]\nname="fastapi"\nversion="1.0"\nsource={git="x"}', "external_source"),
    ],
)
def test_python_lock_reasons(tmp_path: Path, lock: str, reason: str) -> None:
    found = entry(
        tmp_path, {"pyproject.toml": '[project]\ndependencies=["fastapi>=1"]', "poetry.lock": lock}, "fastapi"
    )
    assert found.unknown["fastapi"] == reason


def test_python_requirements_and_rust(tmp_path: Path) -> None:
    files: dict[str, object] = {
        "requirements.txt": "FastAPI[standard]==1.2 ; python_version > '3' # comment\n",
        "Cargo.toml": '[package]\nname="app"\nversion="1.0.0"',
        "rust-toolchain": "1.80.0",
    }
    proposal = propose_scopes(tree(tmp_path, files), library())
    assert next(e for e in proposal.entries if e.stack_id == "fastapi").versions["fastapi"] == "1.2"
    assert next(e for e in proposal.entries if e.stack_id == "rust").versions["rust"] == "1.80.0"


def test_uv_and_mixed_folder(tmp_path: Path) -> None:
    files: dict[str, object] = {
        "pyproject.toml": '[project]\nname="app"\nrequires-python="==3.12.1"\ndependencies=["Fast_API>=1"]',
        "uv.lock": '[[package]]\nname="app"\nversion="0.1"\ndependencies=[{name="fast-api"}]\n[[package]]\nname="fast-api"\nversion="1.2"\nsource={registry="https://pypi.org/simple"}',
        "package.json": {"dependencies": {"react": "^19"}},
        "package-lock.json": {
            "lockfileVersion": 3,
            "packages": {"": {"dependencies": {"react": "^19"}}, "node_modules/react": {"version": "19.1.0"}},
        },
    }
    custom = library()[0].model_copy(
        update={
            "id": "fastapi",
            "detect_packages": ("fast-api",),
            "requires": (),
            "supports": {"fast-api": "1"},
        }
    )
    result = propose_scopes(
        tree(tmp_path, files), stacks() + (custom,) + tuple(s for s in library() if s.id == "python")
    )
    assert next(e for e in result.entries if e.stack_id == "fastapi").versions["fast-api"] == "1.2"
    assert next(e for e in result.entries if e.stack_id == "python").versions["python"] == "3.12.1"
    assert next(e for e in result.entries if e.stack_id == "react").versions["react"] == "19.1.0"


def test_uv_stale_and_manifest_priority(tmp_path: Path) -> None:
    files: dict[str, object] = {
        "pyproject.toml": '[project]\nname="app"\ndependencies=["fastapi>=1"]',
        "requirements.txt": "fastapi==9.0",
        "uv.lock": '[[package]]\nname="app"\nversion="1"\n[[package]]\nname="fastapi"\nversion="1.2"',
    }
    assert entry(tmp_path, files, "fastapi").unknown["fastapi"] == "stale_lock"


def test_cargo_workspace_and_renamed_dependency(tmp_path: Path) -> None:
    custom = library()[0].model_copy(
        update={
            "id": "fastapi",
            "detect_packages": ("real-crate",),
            "requires": (),
            "supports": {"real-crate": "1"},
        }
    )
    files: dict[str, object] = {
        "Cargo.toml": (
            '[workspace]\nmembers=["app"]\n[workspace.dependencies]\nalias={package="real-crate",version="1"}'
        ),
        "app/Cargo.toml": '[package]\nname="app"\nversion="1.0"\n[dev-dependencies]\nalias={workspace=true}',
        "Cargo.lock": '[[package]]\nname="real-crate"\nversion="1.2.3"\nsource="registry+https://example.invalid"',
        "rust-toolchain.toml": '[toolchain]\nchannel="1.80.0"',
    }
    result = propose_scopes(tree(tmp_path, files), library() + (custom,))
    assert (
        next(e for e in result.entries if e.path == "app" and e.stack_id == "fastapi").versions["real-crate"]
        == "1.2.3"
    )
    assert (
        next(e for e in result.entries if e.path == "app" and e.stack_id == "rust").versions["rust"]
        == "1.80.0"
    )


def test_hostile_lock_and_limits(tmp_path: Path) -> None:
    manifest = '[project]\ndependencies=["fastapi>=1"]'
    for i, lock in enumerate(
        ('package = "wrong"', "x=" + "[" * 2000 + "0" + "]" * 2000, 'x="' + "a" * (5 * 1024 * 1024) + '"')
    ):
        assert (
            entry(tmp_path / str(i), {"pyproject.toml": manifest, "poetry.lock": lock}, "fastapi").unknown[
                "fastapi"
            ]
            == "unreadable_lock"
        )


def test_python_lock_is_required_for_pyproject(tmp_path: Path) -> None:
    files: dict[str, object] = {
        "pyproject.toml": '[project]\nrequires-python=">=3.12"\ndependencies=["fastapi==1.2"]'
    }
    proposal = propose_scopes(tree(tmp_path, files), library())
    assert next(e for e in proposal.entries if e.stack_id == "fastapi").unknown["fastapi"] == "no_lock"
    assert (
        next(e for e in proposal.entries if e.stack_id == "python").unknown["python"]
        == "python_version_unknown"
    )


def test_requirements_external_and_exact(tmp_path: Path) -> None:
    files: dict[str, object] = {
        "requirements.txt": "-r other.txt\n-e ./local\nhttps://example.invalid/pkg\nfastapi @ https://example.invalid/pkg\n"
    }
    assert entry(tmp_path, files, "fastapi").unknown["fastapi"] == "external_source"


def test_nearest_lock_and_python_version(tmp_path: Path) -> None:
    files: dict[str, object] = {
        "app/requirements.txt": "fastapi>=1",
        ".python-version": "3.12.2",
        "poetry.lock": '[[package]]\nname="fastapi"\nversion="1.1"',
        "app/poetry.lock": '[[package]]\nname="fastapi"\nversion="1.2"',
    }
    proposal = propose_scopes(tree(tmp_path, files), library())
    assert next(e for e in proposal.entries if e.stack_id == "fastapi").versions["fastapi"] == "1.2"
    assert next(e for e in proposal.entries if e.stack_id == "python").versions["python"] == "3.12.2"
