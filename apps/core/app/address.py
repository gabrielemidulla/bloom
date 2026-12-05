"""Prints where to open Bloom, and a QR code of it for a phone's camera.

`./bloom up` and `./bloom status` run it in the core container, so the host
needs nothing to draw the code:

    python -m app.address http://192.168.1.20:4100

Until the first admin exists, the address is the setup page.
"""

import sys

import segno
import sqlalchemy

from app import db
from app import models


def _has_admin() -> bool:
    """Says whether anyone has set Bloom up; True if that cannot be read."""
    try:
        with db.get_engine().connect() as connection:
            return bool(
                connection.scalar(
                    sqlalchemy.select(
                        sqlalchemy.exists().select_from(models.User)
                    )
                )
            )
    except sqlalchemy.exc.SQLAlchemyError:
        return True


def main(argv: list[str]) -> int:
    """Prints the address given, or its setup page, as text and QR code.

    Args:
        argv: The program name, then the address.

    Returns:
        The exit status.
    """
    if len(argv) != 2:  # noqa: PLR2004 (the program and the address)
        print("Usage: python -m app.address <url>", file=sys.stderr)
        return 2
    url = argv[1].rstrip("/")
    if not _has_admin():
        url += "/setup"
    segno.make(url, error="m").terminal(compact=True)
    print(f"Open Bloom: {url}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
