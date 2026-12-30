"""Export the contract schemas and their TypeScript counterparts."""

import argparse
import hashlib
import importlib
import inspect
import json
import pkgutil
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import get_args

from pydantic.json_schema import models_json_schema

import aegisflow.contracts as contracts
from aegisflow.contracts.base import Contract
from aegisflow.orchestration.registry import Registry, load_registry


def discover_models() -> list[type[Contract]]:
    found: set[type[Contract]] = set()
    for info in pkgutil.iter_modules(contracts.__path__, contracts.__name__ + "."):
        module = importlib.import_module(info.name)
        for _, obj in inspect.getmembers(module, inspect.isclass):
            if issubclass(obj, Contract) and obj is not Contract and obj.__module__ == module.__name__:
                found.add(obj)
    return validate_models(list(found))


def validate_models(models: list[type[Contract]]) -> list[type[Contract]]:
    names: dict[str, type[Contract]] = {}
    pending: list[object] = list(models)
    seen: set[object] = set()
    while pending:
        candidate = pending.pop()
        if candidate in seen:
            continue
        seen.add(candidate)
        pending.extend(get_args(candidate))
        if not inspect.isclass(candidate) or not issubclass(candidate, Contract):
            continue
        model = candidate
        pending.extend(field.annotation for field in model.model_fields.values())
        if model.__name__ in names and names[model.__name__] is not model:
            raise ValueError(f"duplicate model name: {model.__name__}")
        names[model.__name__] = model
    return sorted(set(models), key=lambda model: model.__name__)


def json_bytes(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def _kebab(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "-", name).lower()


def export(root: Path, check: bool = False, *, node_modules: Path | None = None) -> int:
    root = root.resolve()
    node = shutil.which("node")
    generator = (node_modules or root / "web/node_modules") / "json-schema-to-typescript/dist/src/cli.js"
    if node is None:
        print("Node is missing; install Node 22")
        return 2
    if not generator.is_file():
        print("Missing generator; run npm --prefix web ci")
        return 2
    models = discover_models()
    validate_models([*models, Registry])
    registry = load_registry(root)
    files: dict[str, bytes] = {}
    for model in models:
        files[f"contracts/schemas/{_kebab(model.__name__)}.json"] = json_bytes(model.model_json_schema())
    files["contracts/schemas/registry.json"] = json_bytes(registry.model_dump(mode="json", by_alias=True))
    all_models = [*models, Registry]
    refs, definitions = models_json_schema([(model, "validation") for model in all_models])
    combined = {
        "$schema": "http://json-schema.org/draft-07/schema#",
        "title": "Contracts",
        "type": "object",
        "properties": {model.__name__: refs[(model, "validation")] for model in all_models},
        "required": [model.__name__ for model in all_models],
        **definitions,
    }

    def strip_titles(value: object) -> None:
        if isinstance(value, dict):
            # A dict here is a data field named "title", not the annotation.
            if isinstance(value.get("title"), str):
                del value["title"]
            for item in value.values():
                strip_titles(item)
        elif isinstance(value, list):
            for item in value:
                strip_titles(item)

    strip_titles(combined)
    combined["title"] = "Contracts"
    with tempfile.TemporaryDirectory() as temporary:
        schema = Path(temporary) / "combined.json"
        schema.write_bytes(json_bytes(combined))
        result = subprocess.run(
            [node, str(generator), "--input", str(schema), "--no-banner", "--unreachableDefinitions"],
            capture_output=True,
            check=True,
        )
    types = result.stdout.decode("utf-8").replace("\r\n", "\n").rstrip() + "\n\n"
    types += (
        "export type StageId = "
        + " | ".join(json.dumps(stage, ensure_ascii=False) for stage in sorted(registry.stages))
        + ";\n"
    )
    files["web/src/generated/contracts.ts"] = types.encode("utf-8")
    fixture = "backend/tests/fixtures/req071/receipts.json"
    hashes = {path: hashlib.sha256(data).hexdigest() for path, data in files.items()}
    fixture_path = root / fixture
    if fixture_path.is_file():
        hashes[fixture] = hashlib.sha256(fixture_path.read_bytes()).hexdigest()
    elif not check:
        raise FileNotFoundError(fixture)
    files["contracts/manifest.json"] = json_bytes({"files": hashes})
    if check:
        differences = set() if fixture_path.is_file() else {fixture}
        differences.update(
            {
                path
                for path, data in files.items()
                if not (root / path).is_file() or (root / path).read_bytes() != data
            }
        )
        schema_dir = root / "contracts/schemas"
        differences.update(
            p.relative_to(root).as_posix()
            for p in schema_dir.rglob("*")
            if p.is_file() and p.relative_to(root).as_posix() not in files
        )
        manifest = root / "contracts/manifest.json"
        if manifest.is_file():
            try:
                old = json.loads(manifest.read_text(encoding="utf-8"))["files"]
                if old.get(fixture) != hashes.get(fixture):
                    differences.add(fixture)
            except (ValueError, KeyError, AttributeError):
                pass
        for path in sorted(differences):
            print(path)
        return int(bool(differences))
    schema_dir = root / "contracts/schemas"
    for path, data in files.items():
        destination = root / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
    for path in schema_dir.rglob("*"):
        if path.is_file() and path.relative_to(root).as_posix() not in files:
            path.unlink()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    return export(Path(__file__).resolve().parents[2], check=args.check)


if __name__ == "__main__":
    raise SystemExit(main())
