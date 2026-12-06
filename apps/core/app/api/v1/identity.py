"""First-run setup, signing in and out, and your own profile."""

import hmac
import http

import fastapi
import sqlalchemy
from sqlalchemy import exc

from app import deps
from app import models
from app import permissions
from app import problems
from app import ratelimit
from app import schemas
from app import security

router = fastapi.APIRouter()

# Ten wrong passwords for an email or from an address lock it for a while.
_login_limiter = ratelimit.FailureLimiter(max_failures=10, window_seconds=900)


@router.get("/setup/status", tags=["setup"])
def get_setup_status(
    session: deps.DbSession, settings: deps.Settings
) -> schemas.SetupStatus:
    """Says whether this instance still needs its first admin."""
    has_user = session.scalar(
        sqlalchemy.select(sqlalchemy.exists().select_from(models.User))
    )
    return schemas.SetupStatus(
        needs_setup=not has_user, requires_token=bool(settings.setup_token)
    )


@router.post("/setup", status_code=http.HTTPStatus.CREATED, tags=["setup"])
def set_up(
    body: schemas.SetupRequest,
    request: fastapi.Request,
    response: fastapi.Response,
    session: deps.DbSession,
    settings: deps.Settings,
) -> schemas.User:
    """Creates the first admin and signs them in.

    Only works once: the check and the creation happen in one transaction
    that holds a lock on the users table.
    """
    if settings.setup_token and not hmac.compare_digest(
        body.setup_token.encode(), settings.setup_token.encode()
    ):
        raise problems.ApiError(
            http.HTTPStatus.FORBIDDEN,
            "invalid_setup_token",
            "The setup token is wrong. It is the BLOOM_SETUP_TOKEN set on "
            "the server.",
        )
    session.execute(sqlalchemy.text("LOCK TABLE users IN EXCLUSIVE MODE"))
    if session.scalar(
        sqlalchemy.select(sqlalchemy.exists().select_from(models.User))
    ):
        raise problems.ApiError(
            http.HTTPStatus.CONFLICT,
            "already_set_up",
            "This Bloom already has an admin. Sign in instead.",
        )
    user = models.User(
        email=body.email,
        name=body.name,
        role=session.get(models.Role, permissions.ADMIN_ROLE_ID),
        password_hash=security.hash_password(body.password),
    )
    session.add(user)
    token, _ = deps.create_session(session, user)
    session.commit()
    deps.set_session_cookie(request, response, token)
    return schemas.User.of(user)


@router.post("/auth/login", tags=["auth"])
def log_in(
    body: schemas.LoginRequest,
    request: fastapi.Request,
    response: fastapi.Response,
    session: deps.DbSession,
) -> schemas.User:
    """Signs in with an email and password; sets the session cookie."""
    keys = [f"email:{body.email}"]
    if request.client is not None:
        keys.append(f"ip:{request.client.host}")
    retry_after = max(_login_limiter.retry_after(key) for key in keys)
    if retry_after:
        raise problems.ApiError(
            http.HTTPStatus.TOO_MANY_REQUESTS,
            "too_many_attempts",
            f"Too many failed sign-ins. Try again in {retry_after} seconds.",
            headers={"Retry-After": str(retry_after)},
        )
    user = session.scalar(
        sqlalchemy.select(models.User).where(models.User.email == body.email)
    )
    if not security.verify_password(
        user.password_hash if user else None, body.password
    ):
        for key in keys:
            _login_limiter.fail(key)
        raise problems.ApiError(
            http.HTTPStatus.UNAUTHORIZED,
            "invalid_credentials",
            "The email or password is wrong.",
        )
    assert user is not None
    for key in keys:
        _login_limiter.clear(key)
    token, _ = deps.create_session(session, user)
    session.commit()
    deps.set_session_cookie(request, response, token)
    return schemas.User.of(user)


@router.post(
    "/auth/logout", status_code=http.HTTPStatus.NO_CONTENT, tags=["auth"]
)
def log_out(
    user_session: deps.CurrentSession,
    response: fastapi.Response,
    session: deps.DbSession,
) -> None:
    """Ends the current session."""
    session.delete(user_session)
    session.commit()
    response.delete_cookie(deps.COOKIE_NAME)


@router.get("/auth/me", tags=["auth"])
def get_me(user: deps.CurrentUser) -> schemas.Me:
    """Returns the signed-in user, their role and what it allows."""
    return schemas.Me(
        **schemas.User.of(user).model_dump(),
        mode=user.mode,
        permissions=sorted(deps.permissions_of(user.role)),
        modules=user.role.modules,
    )


def ensure_email_free(session: sqlalchemy.orm.Session, email: str) -> None:
    """Checks that no account uses an email yet.

    Raises:
        problems.ApiError: An account already uses it.
    """
    if session.scalar(
        sqlalchemy.select(models.User.id).where(models.User.email == email)
    ):
        raise _email_taken()


def commit_email(session: sqlalchemy.orm.Session) -> None:
    """Commits an account's new email, checked with `ensure_email_free`.

    Two requests may both find the email free; the database lets one have
    it, and the other is answered as if it had come second.

    Raises:
        problems.ApiError: An account took the email meanwhile.
    """
    try:
        session.commit()
    except exc.IntegrityError as error:
        session.rollback()
        diag = getattr(error.orig, "diag", None)
        if getattr(diag, "constraint_name", None) != "users_email_key":
            raise
        raise _email_taken() from None


def _email_taken() -> problems.ApiError:
    return problems.ApiError(
        http.HTTPStatus.CONFLICT,
        "email_taken",
        "An account already uses this email. Use another one.",
    )


@router.patch("/auth/me", tags=["auth"])
def update_me(
    body: schemas.ProfileUpdate,
    user: deps.CurrentUser,
    session: deps.DbSession,
) -> schemas.User:
    """Changes your name, email or mode."""
    if body.email is not None and body.email != user.email:
        ensure_email_free(session, body.email)
        user.email = body.email
    if body.name is not None:
        user.name = body.name
    if body.mode is not None:
        user.mode = body.mode
    commit_email(session)
    return schemas.User.of(user)


@router.post(
    "/auth/password", status_code=http.HTTPStatus.NO_CONTENT, tags=["auth"]
)
def change_password(
    body: schemas.PasswordChange,
    user_session: deps.SignedInSession,
    session: deps.DbSession,
) -> None:
    """Changes your password and signs out your other browsers.

    Paired devices and access tokens keep working; revoke them separately.
    """
    user = user_session.user
    if not security.verify_password(user.password_hash, body.current_password):
        raise problems.ApiError(
            http.HTTPStatus.FORBIDDEN,
            "invalid_credentials",
            "The current password is wrong.",
        )
    user.password_hash = security.hash_password(body.new_password)
    session.execute(
        sqlalchemy.delete(models.Session).where(
            models.Session.user_id == user.id,
            models.Session.id != user_session.id,
            models.Session.kind == "browser",
        )
    )
    session.commit()
