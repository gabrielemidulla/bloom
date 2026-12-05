"""Users, invitations and paired devices."""

import datetime
import http
import json
import uuid

import fastapi
import sqlalchemy
from sqlalchemy import orm

from app import deps
from app import models
from app import problems
from app import ratelimit
from app import schemas
from app import security
from app.api.v1 import identity

router = fastapi.APIRouter()

INVITATION_TTL = datetime.timedelta(days=7)
PAIRING_TTL = datetime.timedelta(minutes=10)
# A pairing code is short enough to type, so guesses are limited per client
# and, against many clients, for everyone: a few live codes among 31^8 stay
# out of reach.
_pair_client_limiter = ratelimit.FailureLimiter(
    max_failures=5, window_seconds=600
)
_pair_global_limiter = ratelimit.FailureLimiter(
    max_failures=30, window_seconds=600
)


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


def _not_found(what: str) -> problems.ApiError:
    return problems.ApiError(
        http.HTTPStatus.NOT_FOUND,
        f"{what}_not_found",
        f"This {what} does not exist. It may have been deleted.",
    )


def _base_urls(request: fastapi.Request, settings: deps.Settings) -> list[str]:
    """Returns the addresses of this instance, the configured one first."""
    urls = [settings.public_url.rstrip("/")] if settings.public_url else []
    seen = str(request.base_url).rstrip("/")
    if seen not in urls:
        urls.append(seen)
    return urls


# Users.


@router.get("/users", tags=["users"])
def list_users(
    _: deps.AdminUser, session: deps.DbSession
) -> list[schemas.User]:
    """Lists every user, oldest first."""
    users = session.scalars(
        sqlalchemy.select(models.User).order_by(models.User.created_at)
    )
    return [schemas.User.model_validate(user) for user in users]


def _get_user(session: orm.Session, user_id: uuid.UUID) -> models.User:
    user = session.get(models.User, user_id)
    if user is None:
        raise _not_found("user")
    return user


def _ensure_another_admin(session: orm.Session, user: models.User) -> None:
    """Refuses to leave the instance without an admin.

    Raises:
        problems.ApiError: The user is the last admin.
    """
    admins = session.scalar(
        sqlalchemy.select(sqlalchemy.func.count()).where(
            models.User.role == models.Role.ADMIN, models.User.id != user.id
        )
    )
    if not admins:
        raise problems.ApiError(
            http.HTTPStatus.CONFLICT,
            "last_admin",
            "This is the only admin. Make someone else an admin first.",
        )


@router.patch("/users/{user_id}", tags=["users"])
def update_user(
    user_id: uuid.UUID,
    body: schemas.UserUpdate,
    _: deps.AdminUser,
    session: deps.DbSession,
) -> schemas.User:
    """Renames a user or changes their role."""
    user = _get_user(session, user_id)
    if body.role == models.Role.MEMBER and user.role == models.Role.ADMIN:
        _ensure_another_admin(session, user)
    if body.role is not None:
        user.role = body.role
    if body.name is not None:
        user.name = body.name
    session.commit()
    return schemas.User.model_validate(user)


@router.delete(
    "/users/{user_id}", status_code=http.HTTPStatus.NO_CONTENT, tags=["users"]
)
def delete_user(
    user_id: uuid.UUID, _: deps.AdminUser, session: deps.DbSession
) -> None:
    """Deletes a user, their sessions and their devices."""
    user = _get_user(session, user_id)
    if user.role == models.Role.ADMIN:
        _ensure_another_admin(session, user)
    session.delete(user)
    session.commit()


# Invitations.


@router.get("/invitations", tags=["invitations"])
def list_invitations(
    _: deps.AdminUser, session: deps.DbSession
) -> list[schemas.Invitation]:
    """Lists the invitations that can still be accepted, newest first."""
    invitations = session.scalars(
        sqlalchemy.select(models.Invitation)
        .where(models.Invitation.expires_at > _now())
        .order_by(models.Invitation.created_at.desc())
    )
    return [schemas.Invitation.model_validate(i) for i in invitations]


@router.post(
    "/invitations", status_code=http.HTTPStatus.CREATED, tags=["invitations"]
)
def create_invitation(
    body: schemas.InvitationCreate,
    request: fastapi.Request,
    user: deps.AdminUser,
    session: deps.DbSession,
    settings: deps.Settings,
) -> schemas.CreatedInvitation:
    """Creates a single-use invitation link, valid for seven days."""
    session.execute(
        sqlalchemy.delete(models.Invitation).where(
            models.Invitation.expires_at < _now()
        )
    )
    token = security.new_token()
    invitation = models.Invitation(
        token_hash=security.hash_token(token),
        role=body.role,
        note=body.note,
        invited_by_id=user.id,
        expires_at=_now() + INVITATION_TTL,
    )
    session.add(invitation)
    session.commit()
    return schemas.CreatedInvitation(
        invitation=schemas.Invitation.model_validate(invitation),
        token=token,
        url=f"{_base_urls(request, settings)[0]}/invite/{token}",
    )


@router.delete(
    "/invitations/{invitation_id}",
    status_code=http.HTTPStatus.NO_CONTENT,
    tags=["invitations"],
)
def delete_invitation(
    invitation_id: uuid.UUID, _: deps.AdminUser, session: deps.DbSession
) -> None:
    """Withdraws an invitation."""
    invitation = session.get(models.Invitation, invitation_id)
    if invitation is None:
        raise _not_found("invitation")
    session.delete(invitation)
    session.commit()


def _find_invitation(session: orm.Session, token: str) -> models.Invitation:
    invitation = session.scalar(
        sqlalchemy.select(models.Invitation).where(
            models.Invitation.token_hash == security.hash_token(token),
            models.Invitation.expires_at > _now(),
        )
    )
    if invitation is None:
        raise problems.ApiError(
            http.HTTPStatus.NOT_FOUND,
            "invitation_invalid",
            "This invitation link is invalid, used or expired. Ask an admin "
            "for a new one.",
        )
    return invitation


@router.get("/invitations/lookup/{token}", tags=["invitations"])
def look_up_invitation(
    token: str, session: deps.DbSession, settings: deps.Settings
) -> schemas.InvitationLookup:
    """Says what an invitation link invites to and who sent it, unused."""
    invitation = _find_invitation(session, token)
    return schemas.InvitationLookup(
        role=invitation.role,
        note=invitation.note,
        expires_at=invitation.expires_at,
        invited_by=invitation.invited_by and invitation.invited_by.name,
        instance_name=settings.instance_name,
    )


@router.post(
    "/invitations/accept",
    status_code=http.HTTPStatus.CREATED,
    tags=["invitations"],
)
def accept_invitation(
    body: schemas.InvitationAccept,
    request: fastapi.Request,
    response: fastapi.Response,
    session: deps.DbSession,
) -> schemas.User:
    """Creates an account with an invitation and signs it in."""
    invitation = _find_invitation(session, body.token)
    identity.ensure_email_free(session, body.email)
    user = models.User(
        email=body.email,
        name=body.name,
        role=invitation.role,
        password_hash=security.hash_password(body.password),
    )
    session.add(user)
    session.delete(invitation)
    token, _ = deps.create_session(session, user)
    session.commit()
    deps.set_session_cookie(request, response, token)
    return schemas.User.model_validate(user)


# Devices.


@router.get("/devices", tags=["devices"])
def list_devices(
    user: deps.CurrentUser, session: deps.DbSession
) -> list[schemas.Device]:
    """Lists your paired devices, newest first."""
    devices = session.scalars(
        sqlalchemy.select(models.Session)
        .where(
            models.Session.user_id == user.id,
            models.Session.device_name.is_not(None),
        )
        .order_by(models.Session.created_at.desc())
    )
    return [schemas.Device.model_validate(device) for device in devices]


@router.delete(
    "/devices/{device_id}",
    status_code=http.HTTPStatus.NO_CONTENT,
    tags=["devices"],
)
def revoke_device(
    device_id: uuid.UUID, user: deps.CurrentUser, session: deps.DbSession
) -> None:
    """Unpairs one of your devices; its token stops working at once."""
    device = session.get(models.Session, device_id)
    if device is None or device.user_id != user.id or not device.device_name:
        raise _not_found("device")
    session.delete(device)
    session.commit()


@router.post(
    "/devices/pairings",
    status_code=http.HTTPStatus.CREATED,
    tags=["devices"],
)
def create_pairing(
    request: fastapi.Request,
    user: deps.CurrentUser,
    session: deps.DbSession,
    settings: deps.Settings,
) -> schemas.Pairing:
    """Creates a single-use code, valid for ten minutes, to pair a device.

    The code is eight characters without look-alikes (no 0, O, 1, I or L),
    so it can be typed as well as scanned.
    """
    session.execute(
        sqlalchemy.delete(models.Pairing).where(
            models.Pairing.expires_at < _now()
        )
    )
    code = security.new_pairing_code()
    pairing = models.Pairing(
        code_hash=security.hash_token(code),
        user_id=user.id,
        expires_at=_now() + PAIRING_TTL,
    )
    session.add(pairing)
    session.commit()
    qr = {
        "v": 1,
        "urls": _base_urls(request, settings),
        "code": code,
        "name": settings.instance_name,
    }
    return schemas.Pairing(
        code=code,
        expires_at=pairing.expires_at,
        qr=json.dumps(qr, separators=(",", ":")),
    )


@router.post(
    "/devices/pair", status_code=http.HTTPStatus.CREATED, tags=["devices"]
)
def pair_device(
    body: schemas.PairRequest,
    request: fastapi.Request,
    session: deps.DbSession,
) -> schemas.PairedDevice:
    """Redeems a pairing code for a device token.

    The code may be typed with or without its dash, in any case. After five
    wrong codes from one client, or thirty from all, in ten minutes, it
    answers 429 with `Retry-After`.
    """
    client = f"ip:{request.client.host}" if request.client else "ip:unknown"
    retry_after = max(
        _pair_client_limiter.retry_after(client),
        _pair_global_limiter.retry_after("all"),
    )
    if retry_after:
        raise problems.ApiError(
            http.HTTPStatus.TOO_MANY_REQUESTS,
            "too_many_attempts",
            f"Too many wrong pairing codes. Try again in {retry_after} "
            "seconds.",
            headers={"Retry-After": str(retry_after)},
        )
    code = security.normalize_pairing_code(body.code)
    user_id = session.scalar(
        sqlalchemy.delete(models.Pairing)
        .where(
            models.Pairing.code_hash == security.hash_token(code),
            models.Pairing.expires_at > _now(),
        )
        .returning(models.Pairing.user_id)
    )
    if user_id is None:
        session.rollback()
        _pair_client_limiter.fail(client)
        _pair_global_limiter.fail("all")
        raise problems.ApiError(
            http.HTTPStatus.NOT_FOUND,
            "pairing_invalid",
            "This pairing code is invalid, used or expired. Show a new code "
            "and try again.",
        )
    user = _get_user(session, user_id)
    token, device = deps.create_session(session, user, device_name=body.name)
    session.commit()
    return schemas.PairedDevice(
        token=token,
        device=schemas.Device.model_validate(device),
        user=schemas.User.model_validate(user),
    )
