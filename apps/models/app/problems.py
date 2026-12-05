"""Errors as RFC 9457 problem documents with a stable `code`."""

from typing import Any

import fastapi
from fastapi import exceptions
import pydantic
from starlette import exceptions as starlette_exceptions

MEDIA_TYPE = "application/problem+json"
_CODES = {
    400: "bad_request",
    401: "unauthorized",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    422: "validation_error",
    429: "queue_full",
    503: "unavailable",
}


class Problem(pydantic.BaseModel):
    """An error, for people first and programs second.

    Attributes:
        type: URI of the problem type; `about:blank` when the code says it.
        title: Short summary of the problem type.
        status: HTTP status code.
        detail: What happened and what to do next.
        code: Stable machine-readable code, e.g. `model_not_downloaded`.
        errors: Field errors of a `validation_error`.
    """

    type: str = "about:blank"
    title: str
    status: int
    detail: str
    code: str
    errors: list[dict[str, Any]] | None = None


class ProblemError(Exception):
    """Raised anywhere to answer with a problem document.

    Args:
        status: HTTP status code.
        code: Stable code.
        title: Short summary.
        detail: What happened and what to do next.
        headers: Extra response headers, e.g. `Retry-After`.
    """

    def __init__(
        self,
        status: int,
        code: str,
        title: str,
        detail: str,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(detail)
        self.problem = Problem(
            title=title, status=status, detail=detail, code=code
        )
        self.headers = headers


def responses(*statuses: int) -> dict[int | str, dict[str, Any]]:
    """Documents problem responses for a route's `responses=` argument."""
    return {
        status: {
            "model": Problem,
            "content": {
                MEDIA_TYPE: {"schema": {"$ref": "#/components/schemas/Problem"}}
            },
        }
        for status in statuses
    }


def _response(
    problem: Problem, headers: dict[str, str] | None = None
) -> fastapi.responses.JSONResponse:
    return fastapi.responses.JSONResponse(
        problem.model_dump(exclude_none=True),
        status_code=problem.status,
        media_type=MEDIA_TYPE,
        headers=headers,
    )


def install(app: fastapi.FastAPI) -> None:
    """Makes every error of the app a problem document."""

    @app.exception_handler(ProblemError)
    async def _problem(
        request: fastapi.Request, error: ProblemError
    ) -> fastapi.Response:
        del request  # Unused.
        return _response(error.problem, error.headers)

    @app.exception_handler(starlette_exceptions.HTTPException)
    async def _http(
        request: fastapi.Request, error: starlette_exceptions.HTTPException
    ) -> fastapi.Response:
        del request  # Unused.
        problem = Problem(
            title=_title(error.status_code),
            status=error.status_code,
            detail=str(error.detail),
            code=_CODES.get(error.status_code, "error"),
        )
        return _response(problem, getattr(error, "headers", None))

    @app.exception_handler(exceptions.RequestValidationError)
    async def _validation(
        request: fastapi.Request, error: exceptions.RequestValidationError
    ) -> fastapi.Response:
        del request  # Unused.
        errors = [
            {"loc": list(item["loc"]), "msg": item["msg"], "type": item["type"]}
            for item in error.errors()
        ]
        problem = Problem(
            title="Invalid request",
            status=422,
            detail="; ".join(
                f"{'.'.join(map(str, item['loc']))}: {item['msg']}"
                for item in errors
            ),
            code="validation_error",
            errors=errors,
        )
        return _response(problem)


def _title(status: int) -> str:
    return _CODES.get(status, "error").replace("_", " ").capitalize()
