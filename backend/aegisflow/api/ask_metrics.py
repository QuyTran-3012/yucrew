"""Số đo token của Ask Manager."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from pydantic import ConfigDict, Field

from aegisflow.api.errors import ApiError
from aegisflow.api.security import require_actor
from aegisflow.api.sessions import Actor
from aegisflow.ask_manager.metrics import metrics
from aegisflow.contracts.base import Contract

router = APIRouter()


class AskShareView(Contract):
    numerator: int
    denominator: int


class AskKindView(Contract):
    model_config = ConfigDict(populate_by_name=True)

    kind: str
    questions: int
    without_model_call: AskShareView = Field(alias="withoutModelCall")
    reused: AskShareView
    known_tokens: int = Field(alias="knownTokens")
    unknown_tokens: int = Field(alias="unknownTokens")
    median_tokens: int | None = Field(alias="medianTokens")


class AskLibraryView(Contract):
    model_config = ConfigDict(populate_by_name=True)

    answers: int
    estimated_tokens: int = Field(alias="estimatedTokens")


class AskMetricsView(Contract):
    model_config = ConfigDict(populate_by_name=True)

    by_kind: tuple[AskKindView, ...] = Field(alias="byKind")
    total: AskKindView
    library: AskLibraryView


def owner(actor: Annotated[Actor, Depends(require_actor)]) -> Actor:
    if actor.kind != "owner":
        raise ApiError(404, "not_found", "Not found")
    return actor


@router.get("/api/v1/ask-manager/metrics", response_model=AskMetricsView)
def read_metrics(
    http: Request,
    actor: Annotated[Actor, Depends(owner)],
    days: Annotated[int, Query(ge=1, le=30)] = 30,
) -> AskMetricsView:
    with http.app.state.engine.connect() as conn:
        result = metrics(conn, actor.id, days=days)
    return AskMetricsView.model_validate(result.model_dump())
