"""RFC 9457 problem documents: every API error, with a stable `code`."""

import http
from typing import Any

import fastapi
from fastapi import encoders
from fastapi import exceptions
import pydantic
from starlette import exceptions as starlette_exceptions

MEDIA_TYPE = "application/problem+json"


class FieldError(pydantic.BaseModel):
    """One invalid field of a request.

    Attributes:
        loc: Where the field is, e.g. `["body", "email"]`.
        message: What is wrong with it.
    """

    loc: list[str | int]
    message: str


class ProblemDetails(pydantic.BaseModel):
    """An error, as an RFC 9457 problem document.

    Attributes:
        type: A URI identifying the kind of problem.
        title: A short summary of the kind of problem.
        status: The HTTP status code.
        detail: What happened and what to do next, for people.
        code: A stable identifier of the problem, for programs.
        errors: The invalid fields, for validation problems.
    """

    type: str = "about:blank"
    title: str
    status: int
    detail: str
    code: str
    errors: list[FieldError] | None = None


# Documents the error shape of every operation in the OpenAPI schema.
RESPONSES: dict[int | str, dict[str, Any]] = {
    "4XX": {"model": ProblemDetails, "description": "Client error"},
    "5XX": {"model": ProblemDetails, "description": "Server error"},
}


class ApiError(Exception):
    """An error the API reports to the caller as a problem document."""

    def __init__(
        self,
        status: int,
        code: str,
        detail: str,
        *,
        headers: dict[str, str] | None = None,
        errors: list[FieldError] | None = None,
    ) -> None:
        """Creates the error.

        Args:
            status: HTTP status code.
            code: Stable snake_case identifier, e.g. `invalid_credentials`.
            detail: What happened and what to do next, for people.
            headers: Extra response headers, e.g. `Retry-After`.
            errors: The invalid fields, for a validation problem.
        """
        super().__init__(detail)
        self.status = status
        self.code = code
        self.detail = detail
        self.headers = headers
        self.errors = errors


def response(
    status: int,
    code: str,
    detail: str,
    headers: dict[str, str] | None = None,
    errors: list[FieldError] | None = None,
) -> fastapi.responses.JSONResponse:
    """Builds a problem response.

    Args:
        status: HTTP status code.
        code: Stable identifier of the problem.
        detail: What happened and what to do next.
        headers: Extra response headers.
        errors: The invalid fields, if any.

    Returns:
        The response.
    """
    body = ProblemDetails(
        title=http.HTTPStatus(status).phrase,
        status=status,
        detail=detail,
        code=code,
        errors=errors,
    )
    return fastapi.responses.JSONResponse(
        body.model_dump(exclude_none=True),
        status_code=status,
        headers=headers,
        media_type=MEDIA_TYPE,
    )


def _code_for(status: int) -> str:
    return http.HTTPStatus(status).phrase.lower().replace(" ", "_")


async def _handle_problem(
    request: fastapi.Request, exc: Exception
) -> fastapi.Response:
    del request  # Unused.
    assert isinstance(exc, ApiError)
    return response(exc.status, exc.code, exc.detail, exc.headers, exc.errors)


async def _handle_http_exception(
    request: fastapi.Request, exc: Exception
) -> fastapi.Response:
    del request  # Unused.
    assert isinstance(exc, starlette_exceptions.HTTPException)
    if exc.status_code == http.HTTPStatus.NOT_FOUND:
        detail = "There is nothing at this address."
    else:
        detail = str(exc.detail)
    return response(
        exc.status_code, _code_for(exc.status_code), detail, exc.headers
    )


async def _handle_validation_error(
    request: fastapi.Request, exc: Exception
) -> fastapi.Response:
    del request  # Unused.
    assert isinstance(exc, exceptions.RequestValidationError)
    errors = [
        FieldError(loc=list(error["loc"]), message=error["msg"])
        for error in encoders.jsonable_encoder(exc.errors())
    ]
    return response(
        http.HTTPStatus.UNPROCESSABLE_CONTENT,
        "validation_failed",
        "Some fields are invalid. Correct them and try again.",
        errors=errors,
    )


async def _handle_unexpected(
    request: fastapi.Request, exc: Exception
) -> fastapi.Response:
    del request, exc  # Unused: the server logs the traceback.
    return response(
        http.HTTPStatus.INTERNAL_SERVER_ERROR,
        "internal_error",
        "Something went wrong on the server. Try again; if it keeps "
        "happening, check the core logs.",
    )


def install(app: fastapi.FastAPI) -> None:
    """Makes the app answer every error with a problem document."""
    app.add_exception_handler(Exception, _handle_unexpected)
    app.add_exception_handler(ApiError, _handle_problem)
    app.add_exception_handler(
        starlette_exceptions.HTTPException, _handle_http_exception
    )
    app.add_exception_handler(
        exceptions.RequestValidationError, _handle_validation_error
    )
