"""Delegations: a module acting for the user whose request it is serving.

Core gives a module with the `tools` permission a delegation token with each
request it forwards (`X-Bloom-Delegation`). The token holds no permissions:
it only names the user, the module and the user's session. Whatever the
module then does with it is checked against that user's authority at the
time, so revoking a role or signing out takes effect at once.
"""

import datetime

import sqlalchemy
from sqlalchemy import orm

from app import models
from app import security

TTL = datetime.timedelta(minutes=15)


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


def mint(
    session: orm.Session, user_session: models.Session, module_id: str
) -> str:
    """Creates a delegation token for a module to act for a user.

    Args:
        session: The database session; this commits.
        user_session: The user session the module's request came from.
        module_id: The module.

    Returns:
        The token, which is not stored.
    """
    session.execute(
        sqlalchemy.delete(models.Delegation).where(
            models.Delegation.expires_at < _now()
        )
    )
    token = security.new_token()
    session.add(
        models.Delegation(
            token_hash=security.hash_token(token),
            user_id=user_session.user_id,
            module_id=module_id,
            session_id=user_session.id,
            expires_at=_now() + TTL,
        )
    )
    session.commit()
    return token


def find(
    session: orm.Session, token: str, module_id: str
) -> models.Delegation | None:
    """Finds a valid delegation of a module and renews it.

    Args:
        session: The database session; this commits.
        token: The token the module presented.
        module_id: The module presenting it, by its module token.

    Returns:
        The delegation, or None if the token is unknown, expired or was
        given to another module.
    """
    delegation = session.get(models.Delegation, security.hash_token(token))
    if (
        delegation is None
        or delegation.module_id != module_id
        or delegation.expires_at < _now()
    ):
        return None
    delegation.expires_at = _now() + TTL
    session.commit()
    return delegation
