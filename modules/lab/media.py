"""Pictures of the Lab: kept once, by their SHA-256, held per person.

Files live in `pictures/` of the module's data directory: `<id>.png` and a
WebP thumbnail `<id>.webp`. A row of `pictures` says a person holds one;
only they may read it. What nothing of theirs uses any more is forgotten
(`sweep`), and a file once no one holds it.
"""

import base64
import dataclasses
import datetime
import hashlib
import http
import io
import os
import pathlib
import tempfile

import bloom_sdk
from bloom_sdk import db as db_lib
from PIL import Image
from PIL import ImageOps

# Uploads are kept at most this large: the model manager shrinks what it is
# given to about a megapixel anyway.
UPLOAD_SIDE = 2048
# The most pixels an upload may have: about 120 MB decoded.
UPLOAD_PIXELS = 40_000_000
# The most pixels a picture the Lab makes or reads may have.
MAX_PIXELS = 16_000_000
_FORMATS = ("PNG", "JPEG", "WEBP")
THUMBNAIL_SIDE = 512


@dataclasses.dataclass(frozen=True)
class Kept:
    """A picture on disk: its id and size."""

    id: str
    width: int
    height: int


def directory(data_dir: pathlib.Path) -> pathlib.Path:
    """Where pictures are kept."""
    return data_dir / "pictures"


def _invalid(detail: str) -> bloom_sdk.ProblemError:
    return bloom_sdk.ProblemError(
        http.HTTPStatus.BAD_REQUEST, "invalid_image", detail
    )


def decode_upload(data: str) -> Image.Image:
    """Decodes a person's picture, upright, at most `UPLOAD_SIDE` a side.

    It is decoded only if it has at most `UPLOAD_PIXELS`, and a large JPEG
    already reduced, so a small file cannot claim gigabytes. Kept in step
    with Images' `_keep_input`: it guards the same door.

    Raises:
        bloom_sdk.ProblemError: `invalid_image`, it is no PNG, JPEG or
            WebP, or it is too large.
    """
    too_large = _invalid(
        f"This picture is larger than {UPLOAD_PIXELS // 1_000_000} "
        "megapixels. Use a smaller one."
    )
    try:
        raw = base64.b64decode(data.partition(",")[2] or data, validate=True)
        with Image.open(io.BytesIO(raw), formats=_FORMATS) as picture:
            if picture.width * picture.height > UPLOAD_PIXELS:
                raise too_large
            picture.draft("RGB", (UPLOAD_SIDE, UPLOAD_SIDE))
            # A phone's photo is stored sideways, with a note to turn it.
            upright = ImageOps.exif_transpose(picture).convert("RGB")
    except (Image.DecompressionBombError, MemoryError) as e:
        raise too_large from e
    except (ValueError, OSError) as e:
        raise _invalid(
            "This is not a picture the Lab can read. Use a PNG, JPEG or WebP."
        ) from e
    upright.thumbnail((UPLOAD_SIDE, UPLOAD_SIDE))
    return upright


def open_png(png: bytes) -> Image.Image:
    """Decodes a PNG the Lab made or was sent by a model, within bounds.

    Raises:
        ValueError: It is not a PNG, or larger than `MAX_PIXELS`.
    """
    with Image.open(io.BytesIO(png), formats=("PNG",)) as picture:
        if picture.width * picture.height > MAX_PIXELS:
            raise ValueError("The picture is too large.")
        return picture.convert("RGB")


def keep(data_dir: pathlib.Path, picture: Image.Image) -> Kept:
    """Saves a picture as PNG with its thumbnail, once, and names it."""
    out = io.BytesIO()
    picture.save(out, format="PNG")
    png = out.getvalue()
    picture_id = hashlib.sha256(png).hexdigest()
    folder = directory(data_dir)
    path = folder / f"{picture_id}.png"
    if path.exists():
        # Newer than a sweep's cutoff, so a sweep under way leaves it.
        for each in (path, folder / f"{picture_id}.webp"):
            each.touch()
    else:
        folder.mkdir(parents=True, exist_ok=True)
        thumbnail = picture.copy()
        thumbnail.thumbnail((THUMBNAIL_SIDE, THUMBNAIL_SIDE))
        _write(folder / f"{picture_id}.webp", thumbnail, "WEBP")
        # Whole or not at all: a run may be reading it.
        _write(path, png, "PNG")
    return Kept(id=picture_id, width=picture.width, height=picture.height)


def _write(path: pathlib.Path, content: bytes | Image.Image, kind: str) -> None:
    with tempfile.NamedTemporaryFile(
        dir=path.parent, suffix=".part", delete=False
    ) as part:
        if isinstance(content, bytes):
            part.write(content)
        else:
            content.save(part, format=kind, quality=85)
    os.replace(part.name, path)


def read(data_dir: pathlib.Path, picture_id: str) -> Image.Image:
    """Opens a kept picture."""
    with Image.open(directory(data_dir) / f"{picture_id}.png") as picture:
        return picture.convert("RGB")


async def hold(db: db_lib.Database, user_id: str, kept: Kept) -> None:
    """Records that a person holds a picture."""
    await db.execute(
        "INSERT INTO pictures (user_id, id, width, height, created_at) "
        "VALUES (?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
        (
            user_id,
            kept.id,
            kept.width,
            kept.height,
            datetime.datetime.now(datetime.UTC).isoformat(),
        ),
    )


async def held(
    db: db_lib.Database, user_id: str, picture_id: str
) -> Kept | None:
    """A picture a person holds, or None."""
    row = await db.fetchone(
        "SELECT id, width, height FROM pictures WHERE user_id = ? AND id = ?",
        (user_id, picture_id),
    )
    return None if row is None else Kept(**row)


# What may name a picture of a person's: the gallery, a workflow (a
# Picture node), a run's events, a cached result. The cheapest first.
_USES = (
    "SELECT 1 FROM gallery WHERE user_id = :user AND picture_id = :id",
    "SELECT 1 FROM workflows WHERE user_id = :user AND document LIKE :like",
    "SELECT 1 FROM run_events e JOIN runs r ON r.id = e.run_id "
    "WHERE r.user_id = :user AND e.data LIKE :like",
    "SELECT 1 FROM results WHERE user_id = :user AND outputs LIKE :like",
)


async def sweep(
    db: db_lib.Database, data_dir: pathlib.Path, since: datetime.datetime
) -> None:
    """Forgets pictures held before `since` that nothing uses, and files.

    A picture held since then is kept even unused: a person may have just
    uploaded it and not saved the workflow that names it yet.
    """
    rows = await db.fetchall(
        "SELECT user_id, id FROM pictures WHERE created_at < ?",
        (since.isoformat(),),
    )
    for row in rows:
        names = {
            "user": row["user_id"],
            "id": row["id"],
            "like": f"%{row['id']}%",
        }
        used = False
        for query in _USES:
            if await db.fetchone(query, names):
                used = True
                break
        if not used:
            await db.execute(
                "DELETE FROM pictures WHERE user_id = :user AND id = :id", names
            )
    folder = directory(data_dir)
    if not folder.is_dir():
        return
    kept = {row["id"] for row in await db.fetchall("SELECT id FROM pictures")}
    for path in folder.iterdir():
        # A file newer than `since` may be one a run is about to hold.
        if (
            path.stem not in kept
            and path.suffix in (".png", ".webp")
            and path.stat().st_mtime < since.timestamp()
        ):
            path.unlink(missing_ok=True)
