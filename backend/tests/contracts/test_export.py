import hashlib
import json
import shutil
from pathlib import Path

import pytest
from pydantic import BaseModel

from aegisflow.contracts.base import Contract
from aegisflow.export_schemas import discover_models, export

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    shutil.copytree(ROOT / "workflows", tmp_path / "workflows")
    shutil.copytree(ROOT / "backend/tests/fixtures/req071", tmp_path / "backend/tests/fixtures/req071")
    return tmp_path


def test_export_is_deterministic(tree: Path) -> None:
    assert export(tree, node_modules=ROOT / "web/node_modules") == 0
    before = {p.relative_to(tree): p.read_bytes() for p in (tree / "contracts").rglob("*.json")}
    before[Path("web/src/generated/contracts.ts")] = (tree / "web/src/generated/contracts.ts").read_bytes()
    assert export(tree, node_modules=ROOT / "web/node_modules") == 0
    assert all(
        (tree / p).read_bytes() == data and b"\r" not in data and data.endswith(b"\n")
        for p, data in before.items()
    )
    assert export(tree, check=True, node_modules=ROOT / "web/node_modules") == 0


def test_check_detects_drift_and_extra(tree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert export(tree, node_modules=ROOT / "web/node_modules") == 0
    schema = next((tree / "contracts/schemas").glob("*.json"))
    schema.write_text("changed", encoding="utf-8")
    (tree / "contracts/schemas/stale.json").write_text("{}", encoding="utf-8")
    (tree / "web/src/generated/contracts.ts").unlink()
    assert export(tree, check=True, node_modules=ROOT / "web/node_modules") == 1
    output = capsys.readouterr().out
    assert schema.name in output and "stale.json" in output and "contracts.ts" in output


def test_manifest_covers_deliverables(tree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert export(tree, node_modules=ROOT / "web/node_modules") == 0
    manifest = json.loads((tree / "contracts/manifest.json").read_text(encoding="utf-8"))
    paths = {p.relative_to(tree).as_posix() for p in (tree / "contracts/schemas").glob("*.json")}
    paths |= {"web/src/generated/contracts.ts", "backend/tests/fixtures/req071/receipts.json"}
    assert set(manifest) == {"files"} and set(manifest["files"]) == paths
    assert all(
        hashlib.sha256((tree / p).read_bytes()).hexdigest() == digest
        for p, digest in manifest["files"].items()
    )
    (tree / "backend/tests/fixtures/req071/receipts.json").write_text("changed", encoding="utf-8")
    assert export(tree, check=True, node_modules=ROOT / "web/node_modules") == 1
    assert "backend/tests/fixtures/req071/receipts.json" in capsys.readouterr().out


def test_discovery_and_duplicate_names() -> None:
    models = discover_models()
    assert models and all(issubclass(model, Contract) and model is not Contract for model in models)
    first = type("Duplicate", (Contract,), {"__module__": "one", "__annotations__": {"value": int}})
    second = type("Duplicate", (Contract,), {"__module__": "two", "__annotations__": {"value": str}})
    from aegisflow.export_schemas import validate_models

    with pytest.raises(ValueError, match="Duplicate"):
        validate_models([first, second])
    assert not issubclass(BaseModel, Contract)


def test_typescript_stage_ids_and_typecheck(tree: Path) -> None:
    import subprocess

    assert export(tree, node_modules=ROOT / "web/node_modules") == 0
    registry = json.loads((tree / "contracts/schemas/registry.json").read_text(encoding="utf-8"))
    types = (tree / "web/src/generated/contracts.ts").read_text(encoding="utf-8")
    assert "export type StageId = " in types
    assert all(json.dumps(stage) in types for stage in registry["stages"])
    assert "export interface Registry" in types
    import re

    assert not re.search(r"export (?:type|interface) \w+\d+\b", types)
    assert "| null" in types
    subprocess.run(
        [
            "node",
            str(ROOT / "web/node_modules/typescript/bin/tsc"),
            "--noEmit",
            "--strict",
            str(tree / "web/src/generated/contracts.ts"),
        ],
        check=True,
    )


def test_discovery_finds_new_module_and_nested_models(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import sys

    import aegisflow.contracts as package

    module = tmp_path / "new_contract.py"
    module.write_text(
        "from aegisflow.contracts.base import Contract\n"
        "class Inner(Contract):\n    value: str\n"
        "class Outer(Contract):\n    inner: Inner\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(package, "__path__", [str(tmp_path)])
    try:
        assert {model.__name__ for model in discover_models()} == {"Inner", "Outer"}
    finally:
        sys.modules.pop("aegisflow.contracts.new_contract", None)


def test_missing_dependencies_return_two(
    tree: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import aegisflow.export_schemas as exporter

    monkeypatch.setattr(exporter.shutil, "which", lambda _: None)
    assert export(tree, node_modules=ROOT / "web/node_modules") == 2
    assert "Node" in capsys.readouterr().out
    monkeypatch.undo()
    assert export(tree, node_modules=tree / "missing") == 2
    assert "npm --prefix web ci" in capsys.readouterr().out


def test_check_reports_missing_fixture(tree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert export(tree, node_modules=ROOT / "web/node_modules") == 0
    (tree / "backend/tests/fixtures/req071/receipts.json").unlink()
    assert export(tree, check=True, node_modules=ROOT / "web/node_modules") == 1
    assert "backend/tests/fixtures/req071/receipts.json" in capsys.readouterr().out


def test_exported_names_are_stable_pascal_case(tree: Path) -> None:
    import re

    assert export(tree, node_modules=ROOT / "web/node_modules") == 0
    types = (tree / "web/src/generated/contracts.ts").read_text(encoding="utf-8")
    names = re.findall(r"^export (?:type|interface|enum) ([^\s=<]+)", types, flags=re.MULTILINE)
    assert names
    assert all("__" not in name and "FrozenMap" not in name for name in names)
    assert all(re.fullmatch(r"[A-Z][A-Za-z0-9]*", name) for name in names)


def test_export_accepts_shared_node_modules(tree: Path) -> None:
    assert export(tree, node_modules=ROOT / "web/node_modules") == 0
    assert export(tree, check=True, node_modules=ROOT / "web/node_modules") == 0


def test_typescript_keeps_every_model_field(tree: Path) -> None:
    import re

    assert export(tree, node_modules=ROOT / "web/node_modules") == 0
    types = (tree / "web/src/generated/contracts.ts").read_text(encoding="utf-8")
    for model in discover_models():
        body = re.search(
            rf"^export interface {model.__name__} \{{\n(.*?)^\}}", types, re.MULTILINE | re.DOTALL
        )
        assert body, model.__name__
        fields = set(re.findall(r"^  (\w+)\??:", body[1], re.MULTILINE))
        assert fields == set(model.model_fields), model.__name__
