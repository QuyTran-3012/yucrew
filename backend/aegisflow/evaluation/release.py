"""Đánh giá phát hành từ biên nhận kiểm thử."""

import hashlib
import re
from datetime import datetime
from pathlib import Path
from typing import Literal

import yaml
from pydantic import Field, model_validator

from aegisflow.contracts.base import Contract
from aegisflow.quality.junit import Status, read_junit

CODES = tuple([f"P0-{i}" for i in range(1, 5)] + [f"P1-{i}" for i in range(1, 10)])
Profile = Literal["linux", "wsl", "windows"]
Evidence = Literal["contract", "simulated", "live"]
LEVELS = ("contract", "simulated", "live")


class CaseRef(Contract):
    suite: str = Field(min_length=1)
    id: str = Field(min_length=1)


class Claim(Contract):
    claim: str = Field(min_length=1)
    tests: tuple[CaseRef, ...]
    open_reason: str | None = None

    @model_validator(mode="after")
    def validate_claim(self):
        if not self.tests and not self.open_reason:
            raise ValueError("claim_missing_tests")
        return self


class MatrixEntry(Contract):
    code: str
    situation: str = Field(min_length=1)
    profiles: tuple[Profile, ...] = Field(min_length=1)
    required_evidence: Evidence
    claims: tuple[Claim, ...] = Field(min_length=1)


class Matrix(Contract):
    entries: tuple[MatrixEntry, ...]
    dependencies: dict[Profile, tuple[str, ...]]
    capabilities: dict[Profile, tuple[str, ...]]

    @model_validator(mode="after")
    def validate_codes(self):
        codes = [entry.code for entry in self.entries]
        if len(codes) != len(CODES) or set(codes) != set(CODES):
            raise ValueError("invalid_codes")
        for group in (self.dependencies, self.capabilities):
            if set(group) != {"linux", "wsl", "windows"}:
                raise ValueError("invalid_names")
            if any(
                not names or len(names) != len(set(names)) or any(not n for n in names)
                for names in group.values()
            ):
                raise ValueError("invalid_names")
        return self


class Current(Contract):
    profile: Profile
    commit: str = Field(min_length=1)
    image_digest: str = Field(min_length=1)
    clis: dict[str, str] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_clis(self):
        if any(not k or not v for k, v in self.clis.items()):
            raise ValueError("invalid_clis")
        return self


class Facts(Contract):
    suite: str = Field(min_length=1)
    profile: Profile
    commit: str = Field(min_length=1)
    cli: str = Field(min_length=1)
    cli_version: str = Field(min_length=1)
    image_digest: str = Field(min_length=1)
    os: str = Field(min_length=1)
    evidence: Evidence
    when: datetime

    @model_validator(mode="after")
    def validate_time(self):
        if self.when.utcoffset() is None:
            raise ValueError("timezone_required")
        return self


class CaseResult(Contract):
    id: str
    status: Status


class Receipt(Facts):
    junit_digest: str
    tests: tuple[CaseResult, ...]


class CaseStatus(Contract):
    suite: str
    id: str
    state: Literal["met", "not_met", "not_measured"]
    reason: str | None


class CodeStatus(Contract):
    code: str
    state: Literal["met", "not_met", "not_measured"]
    reason: str | None
    tests: tuple[CaseStatus, ...]


class Item(Contract):
    name: str
    state: Literal["met", "not_met", "not_measured"]
    reason: str | None


class Approval(Contract):
    approved: bool
    by: str | None = None
    when: datetime | None = None


class ReleaseDecision(Contract):
    profile: Profile
    dependencies: tuple[Item, ...]
    evidence: tuple[CodeStatus, ...]
    capabilities: tuple[Item, ...]
    missing: tuple[str, ...]
    allowed: bool


class UniqueLoader(yaml.SafeLoader):
    pass


def _mapping(loader: UniqueLoader, node: yaml.MappingNode, deep: bool = False) -> dict:
    result = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in result:
            raise ValueError("duplicate_key")
        result[key] = loader.construct_object(value_node, deep=deep)
    return result


UniqueLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)


def load_matrix(path: str | Path) -> Matrix:
    try:
        with Path(path).open(encoding="utf-8") as stream:
            data = yaml.load(stream, Loader=UniqueLoader)
        return Matrix.model_validate(data)
    except (OSError, ValueError, TypeError, KeyError, yaml.YAMLError) as exc:
        raise ValueError("invalid_matrix") from exc


def receipt_from_junit(data: bytes, facts: Facts) -> Receipt:
    report = read_junit(data, facts.suite)
    cases: dict[str, Status] = {}
    order = ("passed", "skipped", "failed")
    for case in report.cases:
        case_id = re.sub(r"\[[^\]]*\]$", "", case.id) if facts.suite == "pytest" else case.id
        old = cases.get(case_id)
        if old is None or order.index(case.status) > order.index(old):
            cases[case_id] = case.status
    return Receipt(
        **facts.model_dump(),
        junit_digest=hashlib.sha256(data).hexdigest(),
        tests=tuple(CaseResult(id=k, status=v) for k, v in cases.items()),
    )


def _matches(test: CaseRef, result: CaseResult) -> bool:
    if test.id == result.id:
        return True
    if test.suite == "pytest" and ".py::" in test.id:
        path, rest = test.id.split(".py::", 1)
        parts = rest.split("::")
        expected = ".".join([path.replace("/", "."), *parts[:-1]]) + "::" + parts[-1]
        return result.id == expected
    if test.suite == "playwright" and "::" not in test.id:
        return result.id.rsplit("::", 1)[-1] == test.id
    return False


def code_status(
    matrix: Matrix, code: str, profile: Profile, receipts: tuple[Receipt, ...], current: Current
) -> CodeStatus:
    entry = next((item for item in matrix.entries if item.code == code), None)
    if entry is None:
        raise ValueError("unknown_code")
    results: list[CaseStatus] = []
    open_reasons = [claim.open_reason for claim in entry.claims if claim.open_reason]
    for claim in entry.claims:
        for test in claim.tests:
            candidates = [
                (r, t) for r in receipts if r.suite == test.suite for t in r.tests if _matches(test, t)
            ]
            same = candidates
            reason = "missing"
            for predicate, mismatch in (
                (lambda r: r.profile == profile, "other_profile"),
                (lambda r: r.commit == current.commit, "other_commit"),
                (lambda r: current.clis.get(r.cli) == r.cli_version, "other_cli"),
                (lambda r: r.image_digest == current.image_digest, "other_image"),
            ):
                if not same:
                    break
                filtered = [(r, t) for r, t in same if predicate(r)]
                if not filtered:
                    reason = mismatch
                    same = []
                    break
                same = filtered
            if same:
                reasons = []
                for cli in current.clis:
                    group = [(r, t) for r, t in same if r.cli == cli]
                    if not group:
                        continue
                    newest = max(r.when for r, _ in group)
                    statuses = {t.status for r, t in group if r.when == newest}
                    if len(statuses) > 1:
                        reasons.append("conflicting")
                    elif statuses != {"passed"}:
                        reasons.append(next(iter(statuses)))
                    else:
                        strong = [
                            (r, t)
                            for r, t in group
                            if LEVELS.index(r.evidence) >= LEVELS.index(entry.required_evidence)
                        ]
                        if not strong:
                            reasons.append("weaker_evidence")
                        else:
                            newest = max(r.when for r, _ in strong)
                            statuses = {t.status for r, t in strong if r.when == newest}
                            if len(statuses) > 1:
                                reasons.append("conflicting")
                            elif statuses != {"passed"}:
                                reasons.append("weaker_evidence")
                reason = next(iter(reasons), "")
            state = (
                "met"
                if not reason
                else ("not_measured" if reason in ("missing", "other_profile") else "not_met")
            )
            results.append(CaseStatus(suite=test.suite, id=test.id, state=state, reason=reason or None))
    reason = (
        "; ".join(open_reasons)
        if open_reasons
        else ("profile_not_applicable" if profile not in entry.profiles else None)
    )
    state = (
        "not_met"
        if reason
        else (
            "not_met"
            if any(x.state == "not_met" for x in results)
            else "not_measured"
            if any(x.state == "not_measured" for x in results)
            else "met"
        )
    )
    return CodeStatus(code=code, state=state, reason=reason, tests=tuple(results))


def evaluate_release(
    profile: Profile,
    matrix: Matrix,
    receipts: tuple[Receipt, ...],
    current: Current,
    *,
    dependencies: dict[str, bool],
    capabilities: dict[str, Approval | dict],
) -> ReleaseDecision:
    required_deps = matrix.dependencies[profile]
    required_caps = matrix.capabilities[profile]
    if set(dependencies) - set(required_deps) or set(capabilities) - set(required_caps):
        raise ValueError("unknown_name")
    deps = tuple(
        Item(
            name=name,
            state="not_measured" if name not in dependencies else "met" if dependencies[name] else "not_met",
            reason="missing" if name not in dependencies else None if dependencies[name] else "not_merged",
        )
        for name in required_deps
    )
    caps_list = []
    for name in required_caps:
        if name not in capabilities:
            caps_list.append(Item(name=name, state="not_measured", reason="missing"))
            continue
        value = capabilities[name]
        approval = value if isinstance(value, Approval) else Approval.model_validate(value)
        ok = approval.approved and bool(approval.by) and approval.when is not None
        caps_list.append(
            Item(name=name, state="met" if ok else "not_met", reason=None if ok else "not_approved")
        )
    caps = tuple(caps_list)
    evidence = tuple(code_status(matrix, code, profile, receipts, current) for code in CODES)
    missing = tuple(
        [f"dependency:{x.name}" for x in deps if x.state != "met"]
        + [f"evidence:{x.code}" for x in evidence if x.state != "met"]
        + [f"capability:{x.name}" for x in caps if x.state != "met"]
    )
    return ReleaseDecision(
        profile=profile,
        dependencies=deps,
        evidence=evidence,
        capabilities=caps,
        missing=missing,
        allowed=not missing,
    )


def main() -> int:
    from aegisflow.evaluation.release_command import main as command_main

    return command_main()


if __name__ == "__main__":
    raise SystemExit(main())
