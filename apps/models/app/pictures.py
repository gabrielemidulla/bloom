"""Pictures sent with a request: read here, never by `sd-server`'s decoder."""

import base64
import io

from PIL import Image
from PIL import ImageOps

from app import problems

# The most pixels a picture sent with a request may have: about 64 MB
# decoded.
PIXELS = 16_000_000
_FORMATS = ("PNG", "JPEG", "WEBP")


def decode(sent: str, mode: str, field: str) -> Image.Image:
    """Reads a base64 PNG, JPEG or WebP, or a data URL of one, upright.

    Args:
        sent: The picture, as sent.
        mode: The PIL mode to give it, `RGB` or `L`.
        field: The request's field it came in, for a refusal.

    Returns:
        The picture.

    Raises:
        problems.ProblemError: `invalid_image`: it is not a picture, or
            has more than `PIXELS`.
    """

    def too_large(size: str) -> problems.ProblemError:
        return problems.ProblemError(
            400,
            "invalid_image",
            "Picture too large",
            f"A picture sent with the request is {size}more than "
            f"{PIXELS // 1_000_000} MP. Send a smaller one.",
            field=field,
        )

    if sent.startswith("data:"):
        header, _, sent = sent.partition(",")
        if not header.endswith(";base64"):
            sent = ""
    try:
        raw = base64.b64decode(sent, validate=True)
        with Image.open(io.BytesIO(raw), formats=_FORMATS) as picture:
            if picture.width * picture.height > PIXELS:
                raise too_large(f"{picture.width}×{picture.height}, ")
            return ImageOps.exif_transpose(picture).convert(mode)
    except (Image.DecompressionBombError, MemoryError) as error:
        raise too_large("") from error
    except (ValueError, OSError) as error:
        raise problems.ProblemError(
            400,
            "invalid_image",
            "Not a picture",
            "A picture sent with the request is not a base64 PNG, JPEG or "
            "WebP. Send it again as one.",
            field=field,
        ) from error


def png(picture: Image.Image) -> str:
    """A picture as the base64 PNG `sd-server` is sent."""
    out = io.BytesIO()
    picture.save(out, format="PNG")
    return base64.b64encode(out.getvalue()).decode()
