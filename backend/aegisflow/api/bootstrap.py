"""API xem trước project, không tạo repository."""

import logging
import re
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request

from aegisflow.api.errors import ApiError
from aegisflow.api.security import require_actor, writer
from aegisflow.api.sessions import Actor
from aegisflow.bootstrap.contracts import Template, TemplateRegistry
from aegisflow.bootstrap.templates import TemplateError
from aegisflow.bootstrap.wizard import Diff, Preview, compare, preview
from aegisflow.contracts.base import Contract
from aegisflow.effective_settings import for_request

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/bootstrap")


class InputView(Contract):
    name: str
    type: str
    maxLength: int
    pattern: str
    mayBeEmpty: bool


class TemplateView(Contract):
    id: str
    version: str
    stack: str
    profiles: tuple[str, ...]
    inputs: tuple[InputView, ...]


class PreviewBody(Contract):
    template: str
    version: str
    profile: str
    options: dict[str, Any]


class CompareBody(Contract):
    left: PreviewBody
    right: PreviewBody


def registry(request: Request) -> TemplateRegistry:
    result = request.app.state.templates
    if result is None:
        raise ApiError(503, "templates_unavailable", "Templates are unavailable")
    return result


def owner(actor: Actor) -> None:
    if actor.kind != "owner":
        raise ApiError(403, "forbidden", "Access denied")


def select_template(request: Request, body: PreviewBody) -> Template:
    template = registry(request).templates.get(body.template, {}).get(body.version)
    if template is None:
        raise ApiError(404, "template_not_found", "Template not found")
    if template.status != "approved":
        raise ApiError(404, "template_withdrawn", "Template is withdrawn")
    return template


def compute(request: Request, body: PreviewBody) -> Preview:
    template = select_template(request, body)
    for name, value in body.options.items():
        spec = template.inputs.get(name)
        if spec is None:
            raise ApiError(422, "invalid_option", "Template options are invalid")
        if spec.value_type == "list" and (
            not isinstance(value, list) or any(not isinstance(item, str) for item in value)
        ):
            raise ApiError(422, "invalid_option", "Template options are invalid", input=name)
    try:
        return preview(template, body.options | {"profile": body.profile}, for_request(request).bootstrap)
    except TemplateError as error:
        code = {"invalid_profile": "profile_invalid", "unknown_option": "invalid_option"}.get(
            error.code, error.code
        )
        extra = {"input": error.path} if code == "invalid_option" and error.path in template.inputs else {}
        raise ApiError(422, code, "Template options are invalid", **extra) from None


@router.get("/templates", response_model=tuple[TemplateView, ...])
def templates(request: Request, actor: Annotated[Actor, Depends(require_actor)]) -> tuple[TemplateView, ...]:
    owner(actor)
    return tuple(
        TemplateView(
            id=t.id,
            version=t.version,
            stack=t.stack,
            profiles=tuple(t.profiles),
            inputs=tuple(
                InputView(
                    name=name,
                    type=spec.value_type,
                    maxLength=spec.max_length,
                    pattern=spec.pattern,
                    mayBeEmpty=spec.value_type == "list" or re.fullmatch(spec.pattern, "") is not None,
                )
                for name, spec in t.inputs.items()
            ),
        )
        for versions in registry(request).templates.values()
        for t in versions.values()
        if t.status == "approved"
    )


@router.post("/previews", response_model=Preview)
def create_preview(body: PreviewBody, request: Request, actor: Annotated[Actor, Depends(writer)]) -> Preview:
    owner(actor)
    return compute(request, body)


@router.post("/previews/compare", response_model=Diff)
def compare_previews(body: CompareBody, request: Request, actor: Annotated[Actor, Depends(writer)]) -> Diff:
    owner(actor)
    return compare(compute(request, body.left), compute(request, body.right))
