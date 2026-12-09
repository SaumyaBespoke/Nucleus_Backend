import logging
import uuid
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse


logger = logging.getLogger("nucleus.api")


def internal_error(message: str, exc: BaseException) -> HTTPException:
    """A safe 500 for an unexpected exception.

    The traceback is logged server-side; the client gets only ``message``,
    never the exception text (which can contain SQL, parameters or paths).
    Use as ``raise internal_error("Error updating X", exc) from exc``.
    """
    logger.error(message, exc_info=(type(exc), exc, exc.__traceback__))
    return HTTPException(status_code=500, detail=message)


def _extract_message(detail: Any, fallback: str) -> str:
    if isinstance(detail, str):
        return detail
    if isinstance(detail, dict):
        return str(detail.get("message", fallback))
    return fallback


def _json_safe(value: Any) -> Any:
    """Return a JSON-serializable copy of a validation detail.

    Pydantic places the original exception on ``ctx``. That object cannot
    be written into the error response.
    """

    if isinstance(value, BaseException):
        return str(value)
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _error_payload(
    request: Request,
    *,
    code: str,
    message: str,
    details: Any = None,
) -> dict[str, Any]:
    request_id = getattr(request.state, "request_id", None)
    payload: dict[str, Any] = {
        "status": "error",
        "code": code,
        "message": message,
        "path": request.url.path,
        "request_id": request_id,
    }
    if details is not None:
        payload["details"] = details
    return payload


def register_exception_handlers(app: FastAPI) -> None:
    @app.middleware("http")
    async def request_context_middleware(request: Request, call_next):
        request_id = request.headers.get("x-request-id") or str(uuid.uuid4())
        request.state.request_id = request_id
        response = await call_next(request)
        response.headers["x-request-id"] = request_id
        return response

    @app.exception_handler(HTTPException)
    async def http_exception_handler(request: Request, exc: HTTPException):
        message = _extract_message(exc.detail, "Request failed")
        payload = _error_payload(
            request,
            code=f"http_{exc.status_code}",
            message=message,
            details=exc.detail if not isinstance(exc.detail, str) else None,
        )
        # Keep headers such as Retry-After (429) and WWW-Authenticate (401).
        return JSONResponse(status_code=exc.status_code, content=payload, headers=getattr(exc, "headers", None))

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(request: Request, exc: RequestValidationError):
        payload = _error_payload(
            request,
            code="validation_error",
            message="Invalid request payload",
            details=_json_safe(exc.errors()),
        )
        return JSONResponse(status_code=422, content=payload)

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception):
        logger.exception("Unhandled error for path %s", request.url.path, exc_info=exc)
        payload = _error_payload(
            request,
            code="internal_server_error",
            message="An unexpected error occurred",
        )
        return JSONResponse(status_code=500, content=payload)
