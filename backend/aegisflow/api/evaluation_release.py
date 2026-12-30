"""Bảng phát hành: phụ thuộc, bằng chứng và capability là ba cột riêng."""

from typing import Literal

from fastapi import APIRouter, Request

from aegisflow.api.errors import ApiError
from aegisflow.api.evaluations import Reader
from aegisflow.api.views import View
from aegisflow.evaluation.release import Matrix, load_matrix
from aegisflow.evaluation.release import Profile as ReleaseProfile
from aegisflow.evaluation.release_state import read_state

router = APIRouter(prefix="/api/v1/evaluations")


class ReleaseItem(View):
    name: str
    state: Literal["met", "not_met", "not_measured"]
    reason: str | None


class ReleaseTest(View):
    suite: str
    id: str
    state: Literal["met", "not_met", "not_measured"]
    reason: str | None


class ReleaseCode(View):
    code: str
    situation: str
    state: Literal["met", "not_met", "not_measured"]
    reason: str | None
    tests: tuple[ReleaseTest, ...]


class ReleaseView(View):
    profile: ReleaseProfile
    commit: str | None
    imageDigest: str | None
    clis: dict[str, str]
    dependencies: tuple[ReleaseItem, ...]
    evidence: tuple[ReleaseCode, ...]
    capabilities: tuple[ReleaseItem, ...]
    missing: tuple[str, ...]
    allowed: bool


def release_matrix(http: Request) -> Matrix:
    try:
        return load_matrix(http.app.state.evals_root / "evals/release/matrix.yaml")
    except ValueError:
        raise ApiError(503, "matrix_unavailable", "The release matrix is unavailable") from None


@router.get("/release", response_model=ReleaseView)
def release(http: Request, actor: Reader, profile: ReleaseProfile | None = None) -> ReleaseView:
    matrix = release_matrix(http)
    host = http.app.state.release_host
    with http.app.state.engine.connect() as conn:
        state = read_state(conn, matrix, profile or host.profile, host.commit)
    decision = state.decision
    situations = {entry.code: entry.situation for entry in matrix.entries}

    def items(values) -> tuple[ReleaseItem, ...]:
        return tuple(ReleaseItem(name=v.name, state=v.state, reason=v.reason) for v in values)

    return ReleaseView(
        profile=decision.profile,
        commit=state.commit,
        imageDigest=state.image_digest,
        clis=state.clis,
        dependencies=items(decision.dependencies),
        evidence=tuple(
            ReleaseCode(
                code=code.code,
                situation=situations[code.code],
                state=code.state,
                reason=code.reason,
                tests=tuple(ReleaseTest(**test.model_dump()) for test in code.tests),
            )
            for code in decision.evidence
        ),
        capabilities=items(decision.capabilities),
        missing=state.missing,
        allowed=not state.missing,
    )
