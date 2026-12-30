"""Lỗi có mã và trace_id. Thân lỗi chỉ chứa metadata, không lặp lại dữ liệu gửi lên."""

from collections.abc import Mapping

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse

_HTTP_CODES = {404: "not_found", 405: "method_not_allowed"}


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, **extra: object) -> None:
        super().__init__(code)
        self.status, self.code, self.message, self.extra = status, code, message, extra


def error_response(error: ApiError, trace_id: str, headers: Mapping[str, str] | None = None) -> JSONResponse:
    body = {**error.extra, "code": error.code, "message": error.message, "trace_id": trace_id}
    return JSONResponse(body, status_code=error.status, headers=headers)


def register_error_handlers(app: FastAPI) -> None:
    def respond(request: Request, error: ApiError, headers: Mapping[str, str] | None = None) -> JSONResponse:
        return error_response(error, request.state.trace_id, headers)

    @app.exception_handler(ApiError)
    def api_error(request: Request, error: ApiError) -> JSONResponse:
        return respond(request, error)

    @app.exception_handler(RequestValidationError)
    def invalid_request(request: Request, error: RequestValidationError) -> JSONResponse:
        return respond(request, ApiError(422, "invalid_request", "The request is not valid"))

    @app.exception_handler(HTTPException)
    def http_error(request: Request, error: HTTPException) -> JSONResponse:
        code = _HTTP_CODES.get(error.status_code, "http_error")
        failure = ApiError(error.status_code, code, "The request could not be handled")
        return respond(request, failure, error.headers)


def database_unavailable(error: Exception) -> ApiError | None:
    """Chỉ lỗi mất kết nối hoặc mở kết nối mới được đổi thành 503."""
    from sqlalchemy.exc import InterfaceError, OperationalError, TimeoutError

    if isinstance(error, TimeoutError):
        return ApiError(503, "database_unavailable", "Database is unavailable")
    if isinstance(error, (OperationalError, InterfaceError)) and (
        error.connection_invalidated or error.statement is None
    ):
        return ApiError(503, "database_unavailable", "Database is unavailable")
    return None
