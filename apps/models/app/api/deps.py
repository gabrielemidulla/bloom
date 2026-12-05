"""Dependencies shared by the routers: authentication and the runtime."""

import secrets
from typing import Annotated

import fastapi
from fastapi import security

from app import config
from app import problems
from app import runtime

_bearer = security.HTTPBearer(auto_error=False)


def require_token(
    credentials: Annotated[
        security.HTTPAuthorizationCredentials | None, fastapi.Depends(_bearer)
    ],
) -> None:
    """Accepts only requests bearing `BLOOM_MODELS_TOKEN`.

    Raises:
        problems.ProblemError: The token is missing or wrong.
    """
    expected = config.get_settings().token.get_secret_value()
    if credentials is None or not secrets.compare_digest(
        credentials.credentials.encode(), expected.encode()
    ):
        raise problems.ProblemError(
            401,
            "unauthorized",
            "Unauthorized",
            "Send the shared secret as `Authorization: Bearer "
            "<BLOOM_MODELS_TOKEN>`.",
            headers={"WWW-Authenticate": "Bearer"},
        )


def _runtime(request: fastapi.Request) -> runtime.Runtime:
    return request.app.state.runtime


Runtime = Annotated[runtime.Runtime, fastapi.Depends(_runtime)]
