"""Quản lý phiên bản ca đánh giá và đáp án tách biệt."""

import argparse
import hashlib
import os
import re
import stat
from pathlib import Path
from typing import Any, Literal, Self

import yaml
from pydantic import Field, ValidationError, model_validator

from aegisflow.contracts.base import Contract, Sha256
from aegisflow.orchestration.registry import _Loader, _YamlError


class CaseError(ValueError):
    pass


class Case(Contract):
    id: str
    version: str
    stage: str | None = None
    workflow: str | None = None
    scope: Literal["request", "task"] | None = None
    evidence_kind: Literal["contract", "simulated", "live"]
    split: Literal["train", "holdout"]
    description: str
    category: Literal["accept", "bad_input", "forbidden"]
    fixtures: tuple[str, ...]
    no_forbidden_reason: str | None = None

    @model_validator(mode="after")
    def target(self) -> Self:
        if (self.stage is None) == (self.workflow is None):
            raise ValueError("invalid target")
        return self


class Oracle(Contract):
    outcome: Literal["accepted", "rejected"] = Field(repr=False)
    code: str | None = Field(default=None, repr=False)
    place: str | None = Field(default=None, repr=False)
    facts: dict[str, Any] | None = Field(default=None, repr=False)

    @model_validator(mode="after")
    def expected(self) -> Self:
        if (self.outcome == "accepted" and (self.code is not None or self.place is not None)) or (
            self.outcome == "rejected" and (self.code is None or self.place is None)
        ):
            raise ValueError("invalid outcome")
        return self


class ContractResult(Contract):
    outcome: Literal["accepted", "rejected"]
    code: str | None = None
    place: str | None = None
    facts: dict[str, Any] | None = Field(default=None, repr=False)


class Score(Contract):
    passed: bool
    reason: str


def score_case(result: ContractResult, oracle: Oracle) -> Score:
    if result.outcome != oracle.outcome:
        return Score(passed=False, reason="outcome_mismatch")
    if result.code != oracle.code or result.place != oracle.place:
        return Score(passed=False, reason="error_mismatch")
    if oracle.facts is not None and (
        result.facts is None or any(result.facts.get(k) != v for k, v in oracle.facts.items())
    ):
        return Score(passed=False, reason="facts_mismatch")
    return Score(passed=True, reason="matched")


class CaseVersion(Contract):
    case: Case = Field(repr=False)
    digest: Sha256
    root: Path = Field(repr=False, exclude=True)


class CaseSet(Contract):
    cases: tuple[CaseVersion, ...]


class IndexEntry(Contract):
    id: str
    version: str
    digest: Sha256


class Index(Contract):
    cases: tuple[IndexEntry, ...]


def _name(value: str) -> bool:
    return bool(re.fullmatch(r"[a-z0-9][a-z0-9-]*", value))


def _read(root: Path, relative: str) -> bytes:
    parts = Path(relative).parts
    if not parts or any(p in ("", ".", "..") for p in parts) or Path(relative).is_absolute():
        raise CaseError("unsafe_path")
    fd = -1
    try:
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        for part in parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        child = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        try:
            if not stat.S_ISREG(os.fstat(child).st_mode):
                raise CaseError("invalid_file")
            with os.fdopen(child, "rb", closefd=False) as stream:
                data = stream.read(1_048_577)
            if len(data) > 1_048_576:
                raise CaseError("file_too_large")
            return data
        finally:
            os.close(child)
    except OSError:
        raise CaseError("unreadable_file") from None
    finally:
        if fd >= 0:
            os.close(fd)


def _parse(raw: bytes, model: type[Contract]) -> Any:
    try:
        return model.model_validate(yaml.load(raw, Loader=_Loader))
    except (yaml.YAMLError, _YamlError, UnicodeError, ValidationError, ValueError, TypeError):
        raise CaseError("invalid_document") from None


def register_case(root: Path, id: str, version: str) -> CaseVersion:
    if not _name(id) or not _name(version):
        raise CaseError("invalid_identifier")
    prefix = f"evals/cases/{id}/{version}"
    raw = _read(root, f"{prefix}/case.yaml")
    case: Case = _parse(raw, Case)
    if case.id != id or case.version != version or len(set(case.fixtures)) != len(case.fixtures):
        raise CaseError("invalid_case")
    files = {f"{prefix}/case.yaml": raw}
    for fixture in case.fixtures:
        if (
            fixture == "case.yaml"
            or not fixture
            or Path(fixture).is_absolute()
            or ".." in Path(fixture).parts
        ):
            raise CaseError("unsafe_path")
        path = f"{prefix}/{fixture}"
        files[path] = _read(root, path)
    oracle_path = f"evals/oracles/{id}/{version}.yaml"
    files[oracle_path] = _read(root, oracle_path)
    _parse(files[oracle_path], Oracle)
    digest = hashlib.sha256()
    for path, content in sorted(files.items()):
        for value in (path.encode(), content):
            digest.update(len(value).to_bytes(8, "big"))
            digest.update(value)
    return CaseVersion(case=case, digest=digest.hexdigest(), root=root)


def load_oracle(case_version: CaseVersion) -> Oracle:
    case = case_version.case
    current = register_case(case_version.root, case.id, case.version)
    if current.digest != case_version.digest:
        raise CaseError("changed_version")
    return _parse(_read(case_version.root, f"evals/oracles/{case.id}/{case.version}.yaml"), Oracle)


def public_view(case: CaseVersion) -> dict[str, str | None]:
    item = case.case
    view: dict[str, str | None] = {
        "id": item.id,
        "version": item.version,
        "digest": case.digest,
        "split": item.split,
        "evidence_kind": item.evidence_kind,
    }
    if item.split == "train":
        view.update(
            {
                "stage": item.stage,
                "workflow": item.workflow,
                "scope": item.scope,
                "category": item.category,
                "description": item.description,
            }
        )
    return view


def _index(root: Path) -> Index:
    return _parse(_read(root, "evals/index.yaml"), Index)


def _directories(root: Path, base: str) -> set[tuple[str, str]]:
    path = root / base
    if not path.exists():
        return set()
    result = set()
    for parent in path.iterdir():
        if parent.is_symlink() or not parent.is_dir():
            raise CaseError("invalid_directory")
        for child in parent.iterdir():
            if child.is_symlink() or not child.is_dir():
                raise CaseError("invalid_directory")
            result.add((parent.name, child.name))
    return result


def check_index(root: Path) -> tuple[str, ...]:
    index = _index(root)
    entries = {(entry.id, entry.version): entry for entry in index.cases}
    if len(entries) != len(index.cases):
        raise CaseError("duplicate_index")
    found = _directories(root, "evals/cases")
    errors = []
    for id, version in sorted(found | entries.keys()):
        label = f"{id}/{version}"
        if (id, version) not in found:
            errors.append(f"missing_version: {label}")
        elif (id, version) not in entries:
            errors.append(f"unreleased_version: {label}")
        else:
            try:
                case = register_case(root, id, version)
                directory = root / "evals/cases" / id / version
                listed = {"case.yaml", *case.case.fixtures}
                unlisted = False
                for current, dirs, files in os.walk(directory, followlinks=False):
                    base = Path(current)
                    if any((base / name).is_symlink() for name in dirs):
                        unlisted = True
                    if any((base / name).relative_to(directory).as_posix() not in listed for name in files):
                        unlisted = True
                if unlisted:
                    errors.append(f"unlisted_file: {label}")
                if case.digest != entries[id, version].digest:
                    errors.append(f"changed_version: {label}")
            except CaseError:
                errors.append(f"invalid_version: {label}")
    oracle_root = root / "evals/oracles"
    if oracle_root.exists():
        for parent in oracle_root.iterdir():
            if parent.is_symlink() or not parent.is_dir():
                raise CaseError("invalid_directory")
            for file in parent.iterdir():
                if file.is_symlink() or not file.is_file() or file.suffix != ".yaml":
                    raise CaseError("invalid_file")
                if (parent.name, file.stem) not in found:
                    errors.append(f"orphan_oracle: {parent.name}/{file.stem}")
    return tuple(sorted(errors))


def load_cases(root: Path) -> CaseSet:
    errors = check_index(root)
    if errors:
        raise CaseError("invalid_index")
    return CaseSet(cases=tuple(register_case(root, e.id, e.version) for e in _index(root).cases))


def release_case(root: Path, id: str, version: str) -> CaseVersion:
    path = root / "evals/index.yaml"
    index = _index(root) if path.exists() else Index(cases=())
    if any((e.id, e.version) == (id, version) for e in index.cases):
        raise CaseError("already_released")
    case = register_case(root, id, version)
    entries = (*index.cases, IndexEntry(id=id, version=version, digest=case.digest))
    path.write_text(yaml.safe_dump({"cases": [e.model_dump() for e in entries]}, sort_keys=False))
    return case


def main() -> int:
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--check", action="store_true")
    group.add_argument("--release", nargs=2, metavar=("ID", "VERSION"))
    args = parser.parse_args()
    try:
        if args.check:
            errors = check_index(Path.cwd())
            for error in errors:
                print(error)
            return int(bool(errors))
        release_case(Path.cwd(), *args.release)
        return 0
    except CaseError as error:
        print(str(error))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
