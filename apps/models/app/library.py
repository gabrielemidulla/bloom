"""The library: LoRAs and checkpoints found on Civitai and Hugging Face.

A person searches a source, opens a result and is shown, before anything
downloads, what it is: its name and creator, its licence in words, what it
costs on disk and what the disk keeps free after, the family of models it
was made for and its trigger words. Whatever Bloom cannot take is refused
there, with the reason: a pickle or unscanned file, an archived model, a
real person unless an admin allows them, mature content past the
admin's ceiling (`max_level`); and, whatever the settings, a minor in
anything past PG-13, a file that can run code or failed its scans, and
an archived or taken-down version.

An import streams the file into the blob store, never past the size the
source gave, checks its SHA-256 against the source's, reads its header
(`tensors`) and decides its family from its own tensor names (`lora`,
`checkpoint`): a source's claim is shown, never trusted. It is then an
**entry**, a YAML file in `<data dir>/catalog/added/`, that requests name
by id: no text a person types ever becomes a path. A LoRA is deleted
unless a picture is being drawn with it. A checkpoint is also a catalog
model (`Model.origin`), which roles are bound to as to any: it draws with
its family's settings (`checkpoint.profile`), within what its family's
measured model needs (`checkpoint.memory`) until its own first pictures
are measured, and is deleted unless a role is bound to it or it is
loaded. Checkpoints are found on Civitai only: Hugging Face names no
single-file checkpoint as such.

Mature content is a bitmask on Civitai (1 PG, 2 PG-13, 4 R, 8 X, 16 XXX):
anything with a bit past the ceiling (PG-13 by default, up to XXX) is left
out of search, offers, imports and thumbnails. Thumbnails are fetched
here, from the source's image host only, and re-encoded as WebP; one
past PG is blurred unless a person asks to see it.

Keys (a Civitai API key, a Hugging Face read token) are entered by an
admin, never shown again, kept AES-GCM-encrypted, and sent only to the
host they are for: a redirect to another host (Civitai's files live on a
storage service) goes without them.
"""

import asyncio
import collections
from collections.abc import AsyncIterator, Callable, Iterator
import contextlib
import dataclasses
import datetime
import enum
import functools
import hashlib
import io
import ipaddress
import logging
import math
import operator
import os
import pathlib
import re
import shutil
import socket
from typing import Annotated, Literal
import urllib.parse
import uuid

from cryptography.hazmat.primitives.ciphers import aead
import httpx
from PIL import Image
from PIL import ImageFilter
import pydantic
import yaml

from app import catalog
from app import checkpoint
from app import lora
from app import problems
from app import state
from app import store as store_lib
from app import tensors

_LOG = logging.getLogger(__name__)
CIVITAI = "https://civitai.com"
_CIVITAI_IMAGES = ("image.civitai.com",)
_NAMES = {"civitai": "Civitai", "hf": "Hugging Face"}
# The most each source gives a page (Civitai refuses more than 100), and
# what a page of Bloom's means: what is left after leaving out what Bloom
# cannot use is often far fewer, so a search asks again for the next page,
# within the same request, until it has this many or has asked this often.
_PAGE = 100
# Measured on Civitai without a key: a call of 100 takes 4 to 5 seconds, so
# a first page is answered after one call that leaves this many.
_ENOUGH = 20
_CALLS = 3
# A Hugging Face repository: owner/name, no dots or dashes first.
_REPO = r"[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*"
_REDIRECTS = 5
_CHUNK = 1 << 20
_NONCE_BYTES = 12
# Mature-content bits a ceiling allows.
LEVELS = {"pg13": 0b11, "r": 0b111, "x": 0b1111, "xxx": 0b11111}
_PG = 1
_PG13 = 0b11
_R = 4
_XXX = 0b10000
_XXX_MASK = 0b11111
# The bits each level a search may ask for adds: PG-13 brings PG.
_RATING = {"pg13": _PG13, "r": _R, "x": 0b1000, "xxx": 0b10000}
_LEVEL_NAMES = {"pg13": "PG-13", "r": "R", "x": "X", "xxx": "XXX"}
# The least an import leaves free: 10 GiB, or a tenth of a smaller disk.
FLOOR_BYTES = 10 * 2**30
FLOOR_SHARE = 0.1
# Civitai's sizes are KiB, as floats; a file may be this much past them.
_SLACK = 1024
_THUMBNAIL_SIDE = 512
_THUMBNAIL_BYTES = 20 * 2**20
_THUMBNAILS_KEPT = 256
_THUMBNAILS_KNOWN = 4096
# The largest picture decoded for a thumbnail: 4096 by 4096, past any
# rendition a source links (Civitai's are 450 wide) and an SDXL picture
# upscaled twice. Decoded, 48 MiB, and as much again converted.
_THUMBNAIL_PIXELS = 4096 * 4096
# Pictures decoded at once: their RAM is outside the ledger.
_DECODES = 2
# Pictures fetched from the source at once, a page showing up to 100,
# and the seconds one may take: a stalled one frees its place.
_FETCHES = 4
_FETCH_SECONDS = 20.0
# Searches asking a source at once, across everyone.
_SEARCHES = 2
# What a request for metadata may take: a source that stops answering
# fails it rather than holding a search's place.
_METADATA_TIMEOUT = httpx.Timeout(10, read=30)
# The probe of a Civitai download: how long it may take, how long its
# answer is kept, and how many answers are.
_PROBE_SECONDS = 5.0
_PROBE_KEPT_SECONDS = 300.0
_PROBES_KEPT = 1024
_BLUR = 24
# Seconds to wait when a source asks to slow down without saying, and the
# most Bloom passes on.
_DEFAULT_WAIT = 60
_MAX_WAIT = 3600
EntryId = Annotated[
    str, pydantic.StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")
]
Source = Literal["civitai", "hf"]
Kind = Literal["lora", "checkpoint"]
Level = Literal["pg13", "r", "x", "xxx"]
# Civitai's model types that are LoRAs, as its API names them.
_LORA_TYPES = ("LORA", "LoCon", "DoRA")
# Civitai's type of a checkpoint, of a primary file that holds a whole one
# (older versions call theirs "Pruned Model"), and its kinds of checkpoint
# that draw from a prompt alone (`baseModelType`).
_CHECKPOINT = "Checkpoint"
_WHOLE_FILE = ("Model", "Pruned Model")
_STANDARD = (None, "Standard")
Sort = Literal["downloads", "likes", "trending", "newest", "updated"]
Period = Literal["all", "year", "month", "week", "day"]
LoraType = Literal["lora", "locon", "dora"]
# How each source names an order; one it lacks is not offered for it.
_SORTS: dict[Source, dict[str, str]] = {
    "civitai": {
        "downloads": "Most Downloaded",
        "likes": "Most Liked",
        "trending": "Hot",
        "newest": "Newest",
    },
    "hf": {
        "downloads": "downloads",
        "likes": "likes",
        "trending": "trendingScore",
        "newest": "createdAt",
        "updated": "lastModified",
    },
}
_PERIODS = {
    "all": "AllTime",
    "year": "Year",
    "month": "Month",
    "week": "Week",
    "day": "Day",
}
_TYPES = {"lora": "LORA", "locon": "LoCon", "dora": "DoRA"}
_KINDS = {"lora": "LoRAs", "checkpoint": "checkpoints"}
# Civitai's licence flag that allows selling pictures, in words: a
# checkpoint whose terms say it is marked for commercial use.
_SELL = "You may sell pictures you make with it."
# What a Hugging Face search asks of each repository.
_HF_FIELDS = ("downloads", "likes", "lastModified", "tags")
_FORMATS = {"SafeTensor": "safetensors", "GGUF": "gguf"}


class LibrarySettings(pydantic.BaseModel):
    """What an admin allows the library.

    Attributes:
        max_level: The most mature content shown or added: `pg13` (the
            default), `r`, `x` or `xxx`.
        allow_real_people: Whether models of real people are shown and
            may be added; off by default.
    """

    max_level: Level = "pg13"
    allow_real_people: bool = False


class LibraryLicense(pydantic.BaseModel):
    """A file's licence, in words.

    Attributes:
        terms: What its creator allows, one sentence each.
        base: The licence of each model of its family it runs on.
        spdx: The licence's id, where the source names one.
    """

    terms: list[str] = []
    base: list[str] = []
    spdx: str | None = None


class LibraryRefusal(pydantic.BaseModel):
    """Why Bloom cannot add a file.

    Attributes:
        code: Stable code, e.g. `unsafe_format`.
        detail: What is wrong, and what to do.
    """

    code: str
    detail: str


class LibrarySearch(pydantic.BaseModel):
    """What to search for. Every filter only narrows what the admin allows.

    Attributes:
        source: Where to search.
        q: Words to look for.
        family: Only what was made for this family.
        sort: The order: most `downloads` or `likes`, `trending`, `newest`
            or, on Hugging Face only, last `updated`.
        period: On Civitai only, the time `downloads`, `likes` and
            `trending` count over.
        tag: Only what has this tag at the source.
        creator: Only what this account at the source made.
        lora_type: On Civitai only, one kind of LoRA: `lora`, `locon`
            or `dora`.
        cursor: The `next` of the page before.
        kind: What to find: `lora`, or `checkpoint` (Civitai only).
        rating: On Civitai only, only these levels (`pg13` brings PG),
            each at most the admin's ceiling; all it allows when unset.
    """

    model_config = pydantic.ConfigDict(extra="forbid")

    source: Source = "civitai"
    q: Annotated[str | None, pydantic.Field(max_length=100)] = None
    family: Annotated[str | None, pydantic.Field(max_length=64)] = None
    sort: Sort = "downloads"
    period: Period = "all"
    tag: Annotated[
        str | None, pydantic.Field(max_length=64, pattern=r"^\w[\w .-]*$")
    ] = None
    creator: Annotated[
        str | None, pydantic.Field(max_length=64, pattern=r"^[\w.-]+$")
    ] = None
    lora_type: LoraType | None = None
    cursor: Annotated[str | None, pydantic.Field(max_length=400)] = None
    kind: Kind = "lora"
    rating: Annotated[
        list[Level] | None, pydantic.Field(min_length=1, max_length=4)
    ] = None


class LibraryCard(pydantic.BaseModel):
    """One search result.

    Attributes:
        source: Where it is.
        kind: `lora` or `checkpoint`.
        id: Its version's id at the source: Civitai's version id, or a
            Hugging Face repository as `owner--name`.
        name: Its name.
        creator: Who made it.
        url: Its page at the source, for people.
        family: The family it was made for, as the source says; checked
            from the file itself when it is added.
        family_name: That family's name for people.
        bytes: Its size, where the source says it before opening.
        nsfw_level: Its mature-content bits (1 PG, 2 PG-13, 4 R, 8 X).
        thumbnail: A picture of it to fetch from `GET /library/thumbnails`.
        blurred: Whether that picture comes blurred: it is not PG.
        trained_words: Words that call it up in a prompt.
        added: The entry it already is, if added.
        downloads: How often it was downloaded: ever on Civitai, in the
            last 30 days on Hugging Face; None where the source does not say.
        likes: Its likes: thumbs up on Civitai, likes on Hugging Face.
        updated_at: When it last changed: its version's publication on
            Civitai, its last commit on Hugging Face.
    """

    source: Source
    kind: Kind = "lora"
    id: str
    name: str
    creator: str | None = None
    url: str
    family: str | None = None
    family_name: str | None = None
    bytes: int | None = None
    nsfw_level: int = _PG
    thumbnail: str | None = None
    blurred: bool = False
    trained_words: list[str] = []
    added: str | None = None
    downloads: int | None = None
    likes: int | None = None
    updated_at: datetime.datetime | None = None


class LibraryPage(pydantic.BaseModel):
    """A page of search results.

    Attributes:
        items: The results Bloom could add, in the source's order.
        next: Pass as `cursor` for the next page; None on the last.
    """

    items: list[LibraryCard]
    next: str | None = None


class LibraryOffer(LibraryCard):
    """What a person is shown before anything downloads.

    Attributes:
        version: Its version's name, where the source has versions.
        trained_on: The model it was trained on, as the source names it:
            one family's LoRAs may act weakly on another of its models.
        file: The file that would be added.
        license: Its licence, in words.
        disk_free_bytes: What the disk has free now.
        disk_free_after_bytes: What it would have free after.
        refusal: Why Bloom cannot add it, if it cannot.
        unchecked: What Bloom could not check about it, in words, for the
            admin to look at on the source's page before adding it.
        image: For a checkpoint, how it would draw when a request does not
            say: its family's settings (`checkpoint.profile`).
        vae_bytes: For an SDXL checkpoint, the shared VAE it would draw
            with that is not on disk yet, which adding it downloads too.
    """

    version: str | None = None
    trained_on: str | None = None
    file: str | None = None
    license: LibraryLicense = LibraryLicense()
    disk_free_bytes: int | None = None
    disk_free_after_bytes: int | None = None
    refusal: LibraryRefusal | None = None
    unchecked: str | None = None
    image: catalog.ImageDefaults | None = None
    vae_bytes: int | None = None


class LibraryOrigin(pydantic.BaseModel):
    """Where an entry came from.

    Attributes:
        source: The source.
        id: Its version's id there.
        url: Its page, for people.
        download: Where the file was fetched.
    """

    source: Source
    id: str
    url: str
    download: str


class LibraryEntry(pydantic.BaseModel):
    """A LoRA or checkpoint added to the library, as its YAML file holds it.

    Attributes:
        id: Its id, which requests name (`civitai-<version>` or
            `hf-<hash>` of its repository and revision); a checkpoint's
            model and variant in the catalog have it too.
        kind: `lora` or `checkpoint`.
        name: Its name.
        creator: Who made it.
        origin: Where it came from.
        sha256: Its file's hash, which names it in the store.
        bytes: Its file's size.
        format: `safetensors` or `gguf`.
        family: The family its tensor names say it was made for.
        license: Its licence, in words.
        nsfw_level: Its mature-content bits at the source.
        covers: The parts of a model it changes: `model`, `text_encoder`.
        trained_words: Words that call it up in a prompt.
        added_at: When it was added.
        trained_on: The base model its source names, which may differ
            from what its tensors say (`family`).
        own_vae: For an SDXL checkpoint, whether it draws with the VAE in
            its file rather than the shared one that does not overflow in
            half precision.
        learned_mb: For a checkpoint, the most it held on a GPU over its
            first pictures at a full grant.
        learned_pictures: How many of those pictures were measured.
    """

    id: EntryId
    kind: Kind = "lora"
    name: str
    creator: str | None = None
    origin: LibraryOrigin
    sha256: catalog.Sha256
    bytes: pydantic.PositiveInt
    format: Literal["safetensors", "gguf"] = "safetensors"
    family: str
    license: LibraryLicense = LibraryLicense()
    nsfw_level: int = _PG
    covers: list[lora.Part] = ["model"]
    trained_words: list[str] = []
    added_at: datetime.datetime
    trained_on: str | None = None
    own_vae: bool = False
    learned_mb: pydantic.PositiveInt | None = None
    learned_pictures: pydantic.NonNegativeInt = 0


class LibraryEntryOut(LibraryEntry):
    """An entry, and what it is now.

    Attributes:
        family_name: Its family's name for people.
        in_use: Whether a picture is being drawn with it now; for a
            checkpoint, also whether a role is assigned to it or it is
            loaded.
    """

    family_name: str
    in_use: bool


class LibraryImportStatus(enum.StrEnum):
    """Lifecycle of an import."""

    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class LibraryImport(pydantic.BaseModel):
    """An import of one file.

    Attributes:
        id: Its id.
        source: Where the file comes from.
        kind: `lora` or `checkpoint`.
        version: Its version's id there.
        entry: The entry it makes.
        name: What it is called.
        status: Running, completed or failed.
        stage: `downloading`, then `checking`.
        bytes_total: Its size, with the shared VAE a checkpoint downloads.
        bytes_done: What has arrived.
        error: Why it failed.
        started_at: When it started.
        finished_at: When it ended.
    """

    id: str
    source: Source
    kind: Kind = "lora"
    version: str
    entry: str
    name: str
    status: LibraryImportStatus
    stage: Literal["downloading", "checking"] = "downloading"
    bytes_total: int
    bytes_done: int = 0
    error: LibraryRefusal | None = None
    started_at: datetime.datetime
    finished_at: datetime.datetime | None = None


class LibraryImportIn(pydantic.BaseModel):
    """What to add.

    Attributes:
        source: Where it is.
        id: Its version's id there, as search and offers give it.
        own_vae: For an SDXL checkpoint, draw with the VAE in its file
            rather than the shared one; ignored for anything else.
    """

    model_config = pydantic.ConfigDict(extra="forbid")

    source: Source
    id: Annotated[str, pydantic.StringConstraints(max_length=200)]
    own_vae: bool = False


class LibrarySettingsOut(LibrarySettings):
    """The library's settings, and which keys are set (never the keys).

    Attributes:
        civitai_key: Whether a Civitai API key is set.
        hf_token: Whether a Hugging Face read token is set.
        families: The families Bloom offers LoRAs and checkpoints for,
            and those it does not, with why.
    """

    civitai_key: bool
    hf_token: bool
    families: list["LibraryFamily"]


class LibraryFamily(pydantic.BaseModel):
    """A model family, and whether Bloom takes LoRAs and checkpoints of it.

    Attributes:
        id: Its id.
        name: Its name for people.
        loras: Whether Bloom offers LoRAs for it.
        why_not: Why not, when it does not.
        checkpoints: Whether Bloom offers its checkpoints.
        why_no_checkpoints: Why not, when it does not.
        models: The catalog's own models of the family.
        logo: Its maker's mark, as a catalog model's `logo`, if it has one.
    """

    id: str
    name: str
    loras: bool
    why_not: str | None = None
    checkpoints: bool = False
    why_no_checkpoints: str | None = None
    models: list[str] = []
    logo: str | None = None


class LibrarySettingsIn(pydantic.BaseModel):
    """A change to the library's settings; what is left out stays.

    Attributes:
        max_level: The most mature content shown or added.
        allow_real_people: Whether models of real people may be added.
        civitai_key: A Civitai API key; empty removes it.
        hf_token: A Hugging Face read token; empty removes it.
    """

    model_config = pydantic.ConfigDict(extra="forbid")

    max_level: Level | None = None
    allow_real_people: bool | None = None
    civitai_key: pydantic.SecretStr | None = None
    hf_token: pydantic.SecretStr | None = None


@dataclasses.dataclass
class _Running:
    record: LibraryImport
    task: asyncio.Task | None = None


class Library:
    """Searching, adding and keeping LoRAs and checkpoints.

    Args:
        root: The data directory.
        catalog: The catalog, for families and their models.
        store: The blob store.
        db: The state database, for settings and keys.
        client: HTTP client (redirects are followed here, by hand).
        secret_key: Encrypts the keys; without it none can be set.
        hf_endpoint: Hugging Face's base URL.
        hf_token: A Hugging Face token from the environment, used when no
            admin set one.
    """

    def __init__(
        self,
        root: pathlib.Path,
        catalog: catalog.Catalog,
        store: store_lib.BlobStore,
        db: state.Store,
        client: httpx.AsyncClient,
        secret_key: str | None,
        hf_endpoint: str,
        hf_token: str | None = None,
    ) -> None:
        self._catalog = catalog
        self._store = store
        self._db = db
        self._client = client
        self._secret_key = secret_key
        self._hf = hf_endpoint.rstrip("/")
        self._hf_env_token = hf_token
        self.directory = root / "catalog" / "added"
        self.directory.mkdir(parents=True, exist_ok=True)
        # Each instance's links to the LoRAs of the picture it draws. No
        # sd-server outlives the manager, so links left by a crash go.
        self.links = root / "loras"
        shutil.rmtree(self.links, ignore_errors=True)
        self.links.mkdir(parents=True)
        self.entries: dict[str, LibraryEntry] = {}
        for path in sorted(self.directory.glob("*.yaml")):
            try:
                entry = LibraryEntry.model_validate(
                    yaml.safe_load(path.read_text())
                )
            except (yaml.YAMLError, pydantic.ValidationError) as error:
                _LOG.warning("Skipping %s: %s", path, error)
                continue
            if entry.id != path.stem:
                _LOG.warning("Skipping %s: it names %s", path, entry.id)
                continue
            self.entries[entry.id] = entry
            if entry.kind == "checkpoint":
                self._put(entry)
        self._imports: dict[str, _Running] = {}
        # Each running import's blobs, kept from storage's reclaim.
        self._importing: dict[str, set[str]] = {}
        self._thumbnails: dict[str, tuple[str, int]] = {}
        self._encoded: dict[tuple[str, bool], bytes] = {}
        self._decoding = asyncio.Semaphore(_DECODES)
        self._fetching = asyncio.Semaphore(_FETCHES)
        self._searching = asyncio.Semaphore(_SEARCHES)
        # By Civitai version: until when its answer to the probe holds, and
        # whether the file needs a signed-in account.
        self._sign_in: dict[str, tuple[float, bool]] = {}
        self._shapes: dict[str, lora.Shape] = {}
        self._bases: dict[str, list[tensors.Header]] = {}
        # By the file's SHA-256: an entry id can come back with another file.
        self._fits: dict[tuple[str, str], lora.Fit] = {}
        # Requests holding each entry, from before their load to their end.
        self._holds: collections.Counter[str] = collections.Counter()
        self.disk_usage = shutil.disk_usage
        # Whether a variant is loaded; the runtime sets it once its
        # scheduler exists.
        self.loaded: Callable[[str], bool] = lambda variant_id: False

    # Settings and keys.

    def settings(self) -> LibrarySettings:
        """The admin's settings."""
        raw = self._db.setting("library")
        return (
            LibrarySettings.model_validate_json(raw)
            if raw
            else LibrarySettings()
        )

    def settings_out(self) -> LibrarySettingsOut:
        """The settings, which keys are set, and the families."""
        return LibrarySettingsOut(
            **self.settings().model_dump(),
            civitai_key=self._db.secret("library.civitai") is not None,
            hf_token=self._db.secret("library.hf") is not None,
            families=[
                LibraryFamily(
                    id=family.id,
                    name=family.name,
                    loras=family.loras,
                    why_not=family.why_not or None,
                    checkpoints=family.checkpoints,
                    why_no_checkpoints=None
                    if family.checkpoints
                    else family.why_no_checkpoints,
                    models=[m.name for m in self.family_models(family.id)],
                    logo=family.logo,
                )
                for family in lora.FAMILIES.values()
            ],
        )

    def update(self, change: LibrarySettingsIn) -> LibrarySettingsOut:
        """Changes the settings; a key given empty is removed.

        Raises:
            problems.ProblemError: A key was given but no secret key is set
                to encrypt it (`secret_key_missing`).
        """
        now = self.settings()
        given = change.model_dump(
            exclude_unset=True, exclude={"civitai_key", "hf_token"}
        )
        self._db.put_setting(
            "library", now.model_copy(update=given).model_dump_json()
        )
        for name, secret in (
            ("library.civitai", change.civitai_key),
            ("library.hf", change.hf_token),
        ):
            if secret is None:
                continue
            value = secret.get_secret_value().strip()
            self._db.put_secret(
                name, self._seal(name, value) if value else None
            )
        return self.settings_out()

    def _seal(self, name: str, value: str) -> bytes:
        if not self._secret_key:
            raise problems.ProblemError(
                409,
                "secret_key_missing",
                "Keys cannot be kept",
                "Bloom has no secret key to encrypt keys with. Set "
                "BLOOM_SECRET_KEY and restart, then enter the key again.",
            )
        nonce = os.urandom(_NONCE_BYTES)
        sealed = _cipher(self._secret_key).encrypt(
            nonce, value.encode(), name.encode()
        )
        return nonce + sealed

    def _key(self, name: str) -> str | None:
        blob = self._db.secret(name)
        if blob is None or not self._secret_key:
            return None
        try:
            plain = _cipher(self._secret_key).decrypt(
                blob[:_NONCE_BYTES], blob[_NONCE_BYTES:], name.encode()
            )
        except Exception:
            _LOG.warning("The %s key cannot be read; enter it again.", name)
            return None
        return plain.decode()

    def _keys(self) -> dict[str, str]:
        """The keys to send, by the host they are for."""
        keys = {}
        if civitai := self._key("library.civitai"):
            keys[urllib.parse.urlsplit(CIVITAI).hostname or ""] = civitai
        if hf := self._key("library.hf") or self._hf_env_token:
            keys[urllib.parse.urlsplit(self._hf).hostname or ""] = hf
        return keys

    # Families.

    def family_models(self, family: str) -> list[catalog.Model]:
        """The catalog's own image models of a family, not those added."""
        return [
            model
            for model in self._catalog.models.values()
            if model.image is not None
            and model.family == family
            and model.origin is None
        ]

    def _prior(self, family: str | None) -> catalog.Variant | None:
        """The measured variant a family's checkpoints start from.

        The first of the catalog's own models of the family that loads
        from one `model` file, as a checkpoint does: SD 1.5 for `sd1`,
        SDXL Lightning for `sdxl`.
        """
        if family is None:
            return None
        return next(
            (
                variant
                for model in self.family_models(family)
                for variant in model.variants
                if variant.engine == "sdcpp"
                and any(f.component == "model" for f in variant.source.files)
            ),
            None,
        )

    def _vae(self, family: str | None) -> catalog.SourceFile | None:
        """The shared VAE a family's checkpoints draw with, if any."""
        prior = self._prior(family)
        if prior is None or family != "sdxl":
            return None
        vae = next(
            (f for f in prior.source.files if f.component == "vae"), None
        )
        if vae is None or vae.hf_repo is not None:
            return vae
        # Copied into a model of its own, it names the repository it is in.
        return vae.model_copy(
            update={
                "hf_repo": prior.source.hf_repo,
                "revision": prior.source.revision,
            }
        )

    def _put(self, entry: LibraryEntry) -> None:
        """Makes a checkpoint entry a catalog model, or updates it."""
        prior = self._prior(entry.family)
        if prior is None:
            _LOG.warning(
                "%s is not usable: the catalog has no %s model to start "
                "its memory from.",
                entry.id,
                entry.family,
            )
            return
        files = [
            catalog.SourceFile(
                path=f"{entry.id}.safetensors",
                bytes=entry.bytes,
                sha256=entry.sha256,
                component="model",
            )
        ]
        vae = None if entry.own_vae else self._vae(entry.family)
        if vae is not None:
            files.append(vae)
        family = lora.FAMILIES[entry.family]
        try:
            self._catalog.put(
                catalog.Model(
                    id=entry.id,
                    name=entry.name,
                    maker=catalog.Maker(
                        id=_slug(entry.creator), name=entry.creator
                    )
                    if entry.creator and _slug(entry.creator)
                    else None,
                    logo=entry.origin.source
                    if entry.origin.source == "civitai"
                    else "huggingface",
                    capability=catalog.Capability.IMAGE,
                    license=catalog.License(
                        spdx=entry.license.spdx
                        or f"LicenseRef-{_NAMES[entry.origin.source]}",
                        commercial=_SELL in entry.license.terms,
                    ),
                    image=checkpoint.profile(entry.family, entry.trained_on),
                    family=entry.family,
                    description=f"{family.name} checkpoint added from "
                    f"{_NAMES[entry.origin.source]}.",
                    variants=[
                        catalog.Variant(
                            id=entry.id,
                            engine="sdcpp",
                            source=catalog.Source(files=files),
                            memory=checkpoint.memory(
                                prior.memory,
                                sum(f.bytes for f in files),
                                entry.learned_mb,
                            ),
                            devices=prior.devices,
                            quality=prior.quality,
                        )
                    ],
                    origin=catalog.Origin(
                        source=entry.origin.source,
                        url=entry.origin.url,
                        entry=entry.id,
                    ),
                )
            )
        except (catalog.CatalogError, pydantic.ValidationError) as error:
            _LOG.warning("%s is not usable: %s", entry.id, error)

    def _base_license(self, family: str | None) -> list[str]:
        if family is None:
            return []
        return [
            f"{model.name}: {_spdx_words(model.license)}"
            for model in self.family_models(family)
        ]

    # Search and offers.

    async def search(self, search: LibrarySearch) -> LibraryPage:
        """A page of LoRAs or checkpoints Bloom could add, from a source.

        The source is asked again for its next page, within this call, while
        fewer than `_ENOUGH` usable results came back, at most `_CALLS`
        times.

        Raises:
            problems.ProblemError: Bloom takes none of the kind for the
                family, the source cannot sort or filter as asked, a
                rating is past the ceiling, or the source failed or asks to
                slow down before anything was found.
        """
        families = _offered(search.family, search.kind)
        _check_supported(search)
        _check_rating(search, self.settings().max_level)
        fetch = (
            self._civitai_search
            if search.source == "civitai"
            else self._hf_search
        )
        found: dict[str, LibraryCard] = {}
        cursor = search.cursor
        # A page may ask the source three times: how many pages ask at once
        # is bounded, so no one can multiply what Bloom asks of a source.
        async with self._searching:
            for call in range(_CALLS):
                try:
                    page = await fetch(search, families, cursor)
                except problems.ProblemError:
                    # What was found stands; the cursor asks again from here.
                    if call:
                        break
                    raise
                for card in page.items:
                    found.setdefault(card.id, card)
                # A source that hands back the cursor it was given is done.
                cursor = page.next if page.next != cursor else None
                if cursor is None or len(found) >= _ENOUGH:
                    break
        return LibraryPage(items=list(found.values()), next=cursor)

    async def offer(self, source: Source, version: str) -> LibraryOffer:
        """What one file is, and whether Bloom can add it.

        Raises:
            problems.ProblemError: The source has no such version, or failed.
        """
        if source == "civitai":
            if not re.fullmatch(r"[0-9]{1,12}", version):
                raise _not_found(source, version)
            offer = await self._civitai_offer(version)
        else:
            offer = await self._hf_offer(version)
        entry_id = self._entry_id(source, offer)
        offer.added = entry_id if entry_id in self.entries else None
        family = lora.FAMILIES.get(offer.family or "")
        if offer.kind == "checkpoint" and family and family.checkpoints:
            if offer.refusal is None and self._prior(offer.family) is None:
                name = lora.FAMILIES[offer.family].name
                offer.refusal = LibraryRefusal(
                    code="family_unmeasured",
                    detail=f"This Bloom's catalog has no {name} model whose "
                    "memory was measured, so Bloom cannot tell what a "
                    f"{name} checkpoint needs. Choose another family.",
                )
            offer.image = checkpoint.profile(offer.family, offer.trained_on)
            vae = self._vae(offer.family)
            if vae is not None and not self._store.has(vae):
                offer.vae_bytes = self._store.file_missing_bytes(vae)
        if offer.bytes is not None:
            disk = self.disk_usage(self._store.root)
            # What running imports will still write is as good as used.
            free = disk.free - sum(
                job.record.bytes_total - job.record.bytes_done
                for job in self._imports.values()
                if job.record.status is LibraryImportStatus.RUNNING
            )
            offer.disk_free_bytes = free
            offer.disk_free_after_bytes = (
                free - offer.bytes - (offer.vae_bytes or 0)
            )
            floor = min(FLOOR_BYTES, int(disk.total * FLOOR_SHARE))
            if offer.refusal is None and offer.disk_free_after_bytes < floor:
                offer.refusal = LibraryRefusal(
                    code="disk_full",
                    detail=f"Adding it would leave "
                    f"{_gb(offer.disk_free_after_bytes)} free, and Bloom "
                    f"keeps at least {_gb(floor)} free for models to run. "
                    "Free some space (Models › Storage), then try again.",
                )
        return offer

    async def _civitai_search(
        self,
        search: LibrarySearch,
        families: list[lora.Family],
        cursor: str | None,
    ) -> LibraryPage:
        mask = LEVELS[self.settings().max_level]
        # Within the ceiling, as `_check_rating` made sure.
        wanted = (
            functools.reduce(
                operator.or_,
                (_RATING[level] for level in search.rating or []),
                0,
            )
            or mask
        )
        if search.kind == "checkpoint":
            kinds = [_CHECKPOINT]
        elif search.lora_type:
            kinds = [_TYPES[search.lora_type]]
        else:
            kinds = list(_LORA_TYPES)
        params: list[tuple[str, str | int]] = [
            ("types", kind) for kind in kinds
        ]
        params += [
            ("limit", _PAGE),
            ("sort", _SORTS["civitai"][search.sort]),
            ("period", _PERIODS[search.period]),
        ]
        params += [
            ("baseModels", base) for each in families for base in each.civitai
        ]
        # Civitai leaves out what it marks mature unless asked for it, so
        # the answer is always given; each card is still checked. It takes
        # no finer level without a key (`browsingLevel` is refused).
        mature = "true" if wanted & ~_PG13 else "false"
        params.append(("nsfw", mature))
        if search.q:
            params.append(("query", search.q))
        if search.tag:
            params.append(("tag", search.tag))
        if search.creator:
            params.append(("username", search.creator))
        if cursor:
            params.append(("cursor", cursor[:200]))
        data = await self._json("civitai", f"{CIVITAI}/api/v1/models", params)
        items = []
        for model in data.get("items") or []:
            card = self._civitai_card(
                model, mask, families, search.kind, wanted
            )
            if card is not None:
                items.append(card)
        metadata = data.get("metadata") or {}
        return LibraryPage(items=items, next=metadata.get("nextCursor") or None)

    def _civitai_card(
        self,
        model: dict,
        mask: int,
        families: list[lora.Family],
        kind: Kind = "lora",
        wanted: int | None = None,
    ) -> LibraryCard | None:
        """A result, or None for one Bloom would never add.

        A checkpoint's version must draw from a prompt alone and its file
        be one SafeTensors file of a whole model, as its source says; its
        own tensors are checked when it is added. `wanted` narrows the
        ceiling, `mask`, to the levels a search asked for, by the most
        mature level the result has.
        """
        level = _listed(model.get("nsfwLevel"))
        if level & ~mask or (model.get("minor") and level & ~_PG13):
            return None
        if wanted is not None and not _top(level) & wanted:
            return None
        if model.get("mode") or model.get("availability") not in (
            None,
            "Public",
        ):
            return None
        if model.get("poi") and not self.settings().allow_real_people:
            return None
        offered = {base: each for each in families for base in each.civitai}
        for version in model.get("modelVersions") or []:
            family = offered.get(version.get("baseModel"))
            if family is None:
                continue
            files = version.get("files") or []
            main = next((f for f in files if f.get("primary")), None) or (
                files[0] if files else {}
            )
            if kind == "checkpoint" and (
                version.get("baseModelType") not in _STANDARD
                or main.get("type") not in _WHOLE_FILE
                or (main.get("metadata") or {}).get("format") != "SafeTensor"
            ):
                continue
            stats = model.get("stats") or {}
            card = LibraryCard(
                source="civitai",
                kind=kind,
                id=str(version.get("id")),
                name=str(model.get("name") or "Untitled"),
                creator=(model.get("creator") or {}).get("username"),
                url=f"{CIVITAI}/models/{model.get('id')}"
                f"?modelVersionId={version.get('id')}",
                family=family.id,
                family_name=family.name,
                bytes=_kib(main.get("sizeKB")),
                nsfw_level=level,
                trained_words=_words(version.get("trainedWords")),
                downloads=_count(stats.get("downloadCount")),
                likes=_count(stats.get("thumbsUpCount")),
                updated_at=_when(version.get("publishedAt")),
            )
            card.thumbnail, card.blurred = self._civitai_picture(
                version.get("images"), mask
            )
            card.added = (
                f"civitai-{card.id}"
                if f"civitai-{card.id}" in self.entries
                else None
            )
            return card
        return None

    def _civitai_picture(
        self, images: list[dict] | None, mask: int, *, blur: bool = False
    ) -> tuple[str | None, bool]:
        """Registers a version's first picture Bloom may show.

        Args:
            images: The version's pictures.
            mask: The levels the ceiling allows.
            blur: Whether to blur it whatever its level, as a picture past
                PG is: a refused real person's.
        """
        for image in images or []:
            level = _rated(image.get("nsfwLevel"))
            url = image.get("url") or ""
            host = urllib.parse.urlsplit(url).hostname
            if image.get("type") != "image" or level & ~mask:
                continue
            if host not in _CIVITAI_IMAGES or image.get("minor"):
                continue
            # The source's own smaller rendition, rather than the original.
            url = re.sub(r"/original=true/", "/width=450/", url)
            key = hashlib.sha256(url.encode()).hexdigest()[:32]
            if len(self._thumbnails) >= _THUMBNAILS_KNOWN:
                self._thumbnails.pop(next(iter(self._thumbnails)))
            # Counted PG-13 to blur it: within any ceiling, revealed alike.
            shown = level | _PG13 if blur else level
            self._thumbnails[key] = (url, shown)
            return key, shown != _PG
        return None, False

    async def _civitai_offer(self, version_id: str) -> LibraryOffer:
        version = await self._json(
            "civitai", f"{CIVITAI}/api/v1/model-versions/{version_id}"
        )
        model_id = version.get("modelId")
        if not isinstance(model_id, int):
            raise _source_error("civitai", "named no model for the version")
        model = await self._json(
            "civitai", f"{CIVITAI}/api/v1/models/{model_id}"
        )
        settings = self.settings()
        mask = LEVELS[settings.max_level]
        family = next(
            (
                each
                for each in lora.FAMILIES.values()
                if version.get("baseModel") in each.civitai
            ),
            None,
        )
        files = version.get("files") or []
        main = next((f for f in files if f.get("primary")), None) or (
            files[0] if files else {}
        )
        level = _listed(
            _rated(model.get("nsfwLevel")) | int(version.get("nsfwLevel") or 0)
        )
        stats = model.get("stats") or {}
        offer = LibraryOffer(
            source="civitai",
            kind="checkpoint" if model.get("type") == _CHECKPOINT else "lora",
            id=str(version.get("id")),
            name=str(model.get("name") or "Untitled"),
            version=version.get("name"),
            creator=(model.get("creator") or {}).get("username"),
            url=f"{CIVITAI}/models/{model.get('id')}"
            f"?modelVersionId={version.get('id')}",
            family=family.id if family else None,
            family_name=family.name if family else None,
            trained_on=str(version.get("baseModel") or "")[:200] or None,
            bytes=_kib(main.get("sizeKB")),
            file=main.get("name"),
            nsfw_level=level,
            trained_words=_words(version.get("trainedWords")),
            downloads=_count(stats.get("downloadCount")),
            likes=_count(stats.get("thumbsUpCount")),
            updated_at=_when(version.get("publishedAt")),
            license=LibraryLicense(
                terms=_civitai_terms(model),
                base=self._base_license(family.id if family else None),
            ),
        )
        offer.refusal = _civitai_refusal(
            model, version, main, family, level, settings, offer.kind
        )
        if offer.refusal is None and not self._key("library.civitai"):
            offer.refusal = await self._civitai_sign_in(offer.id)
        offer.thumbnail, offer.blurred = self._civitai_picture(
            version.get("images"),
            mask,
            blur=offer.refusal is not None
            and offer.refusal.code == "real_person",
        )
        return offer

    async def _civitai_sign_in(self, version_id: str) -> LibraryRefusal | None:
        """Refuses a file Civitai gives only to people signed in, keyless.

        Its creator may ask for that, and only the download says so: asked
        for its first byte without a key, it answers 401, not a redirect.
        Nothing is followed, read or sent but the address, and the answer
        is kept a few minutes. Any other answer, or none, refuses nothing
        here: an import says what goes wrong, if anything does.
        """
        now = asyncio.get_running_loop().time()
        kept = self._sign_in.get(version_id)
        if kept is None or kept[0] < now:
            kept = (now + _PROBE_KEPT_SECONDS, await self._probe(version_id))
            if len(self._sign_in) >= _PROBES_KEPT:
                self._sign_in.pop(next(iter(self._sign_in)))
            self._sign_in[version_id] = kept
        if not kept[1]:
            return None
        return LibraryRefusal(
            code="key_required",
            detail="Its creator lets only people signed in to Civitai "
            "download it. An admin adds a Civitai API key in Models › Find "
            "› Settings, then it can be added.",
        )

    async def _probe(self, version_id: str) -> bool:
        """Whether Civitai answers a keyless download of a version with 401."""
        request = self._client.build_request(
            "GET",
            f"{CIVITAI}/api/download/models/{version_id}",
            headers={"Range": "bytes=0-0"},
        )
        try:
            async with asyncio.timeout(_PROBE_SECONDS):
                reply = await self._client.send(
                    request, stream=True, follow_redirects=False
                )
                await reply.aclose()
        except (httpx.HTTPError, TimeoutError):
            return False
        # Held to `_stream`'s rule: an answer from this machine or its
        # network, or not over https, says nothing.
        if request.url.scheme != "https" or _private_peer(reply):
            return False
        return reply.status_code == httpx.codes.UNAUTHORIZED

    async def _hf_search(
        self,
        search: LibrarySearch,
        families: list[lora.Family],
        cursor: str | None,
    ) -> LibraryPage:
        params: list[tuple[str, str | int]] = [
            ("filter", "lora"),
            ("limit", _PAGE),
            ("sort", _SORTS["hf"][search.sort]),
        ]
        params += [("expand[]", field) for field in _HF_FIELDS]
        if len(families) == 1 and families[0].hf:
            params.append(("filter", f"base_model:adapter:{families[0].hf[0]}"))
        else:
            params.append(("pipeline_tag", "text-to-image"))
        if search.q:
            params.append(("search", search.q))
        if search.tag:
            params.append(("filter", search.tag))
        if search.creator:
            params.append(("author", search.creator))
        if cursor:
            params.append(("cursor", cursor[:400]))
        reply = await self._get("hf", f"{self._hf}/api/models", params)
        data = reply.json()
        mask = LEVELS[self.settings().max_level]
        items = []
        for model in data if isinstance(data, list) else []:
            card = self._hf_card(model, mask, families)
            if card is not None:
                items.append(card)
        return LibraryPage(items=items, next=_next_cursor(reply))

    def _hf_card(
        self, model: dict, mask: int, families: list[lora.Family]
    ) -> LibraryCard | None:
        repo = str(model.get("id") or "")
        if not re.fullmatch(_REPO, repo):
            return None
        tags = model.get("tags") or []
        level = _hf_level(tags)
        if level & ~mask:
            return None
        family = _hf_family(tags, families)
        if family is None:
            return None
        card = LibraryCard(
            source="hf",
            id=repo.replace("/", "--"),
            name=repo.partition("/")[2],
            creator=repo.partition("/")[0],
            url=f"{self._hf}/{repo}",
            family=family.id,
            family_name=family.name,
            nsfw_level=level,
            downloads=_count(model.get("downloads")),
            likes=_count(model.get("likes")),
            updated_at=_when(model.get("lastModified")),
        )
        card.added = next(
            (
                entry.id
                for entry in self.entries.values()
                if entry.origin.source == "hf" and entry.origin.id == card.id
            ),
            None,
        )
        return card

    async def _hf_offer(self, version: str) -> LibraryOffer:
        repo = version.replace("--", "/", 1)
        if not re.fullmatch(_REPO, repo) or "--" in repo:
            raise _not_found("hf", version)
        model = (
            await self._get(
                "hf",
                f"{self._hf}/api/models/{repo}",
                [("blobs", "true")],
            )
        ).json()
        card = model.get("cardData") or {}
        tags = model.get("tags") or []
        level = _hf_level(tags)
        family = _hf_family(tags, list(lora.FAMILIES.values()))
        files = [
            sibling
            for sibling in model.get("siblings") or []
            if str(sibling.get("rfilename", "")).endswith(
                (".safetensors", ".gguf")
            )
            and "/" not in str(sibling.get("rfilename"))
            and (sibling.get("lfs") or {}).get("sha256")
        ]
        # The file people mean: the only one, else one named a LoRA, else
        # the largest.
        files.sort(
            key=lambda f: (
                "lora" not in f["rfilename"].lower(),
                -int(f["lfs"].get("size") or 0),
            )
        )
        main = files[0] if files else None
        spdx = card.get("license") or None
        words = card.get("instance_prompt")
        offer = LibraryOffer(
            source="hf",
            id=version,
            name=repo.partition("/")[2],
            creator=model.get("author") or repo.partition("/")[0],
            url=f"{self._hf}/{repo}",
            version=str(model.get("sha") or "")[:12] or None,
            family=family.id if family else None,
            family_name=family.name if family else None,
            trained_on=next(iter(_hf_bases(tags)), None),
            bytes=int(main["lfs"]["size"]) if main else None,
            file=main["rfilename"] if main else None,
            nsfw_level=level,
            trained_words=_words([words] if isinstance(words, str) else words),
            downloads=_count(model.get("downloads")),
            likes=_count(model.get("likes")),
            updated_at=_when(model.get("lastModified")),
            license=LibraryLicense(
                terms=[
                    f"Licence: {spdx}. Read it on the model's page before "
                    "you use or share what you make."
                    if spdx
                    else "It names no licence: ask its creator before you "
                    "share what you make."
                ],
                base=self._base_license(family.id if family else None),
                spdx=spdx,
            ),
        )
        offer.refusal = self._hf_refusal(model, main, family, level)
        offer.unchecked = (
            "Hugging Face does not rate this, and does not mark models of "
            "real people or minors: Bloom cannot check what it depicts. "
            "Look at its page before adding it."
        )
        return offer

    def _hf_refusal(
        self,
        model: dict,
        main: dict | None,
        family: lora.Family | None,
        level: int,
    ) -> LibraryRefusal | None:
        if level & ~LEVELS[self.settings().max_level]:
            return _too_mature()
        if main is None:
            return LibraryRefusal(
                code="unsafe_format",
                detail="It has no SafeTensors or GGUF file Bloom can check. "
                "Bloom never adds pickle files (.ckpt, .pt), which can run "
                "code.",
            )
        if model.get("gated") and not self._keys().get(
            urllib.parse.urlsplit(self._hf).hostname or ""
        ):
            return LibraryRefusal(
                code="key_required",
                detail="It is gated: accept its licence on Hugging Face, "
                "then an admin adds a Hugging Face read token in Models › "
                "Find › Settings.",
            )
        return _family_refusal(family)

    def _entry_id(self, source: Source, offer: LibraryOffer) -> str:
        if source == "civitai":
            return f"civitai-{offer.id}"
        # By revision, as Civitai's by version: another file is another
        # entry, so nothing keyed by an id (the Lab's cache) mistakes one
        # for the other.
        named = f"{offer.id}@{offer.version}"
        return "hf-" + hashlib.sha256(named.encode()).hexdigest()[:16]

    # Imports.

    def imports(self) -> list[LibraryImport]:
        """Every import of this run, newest first."""
        return [job.record for job in reversed(self._imports.values())]

    def active_files(self) -> set[str]:
        """The blobs entries and running imports keep.

        A checkpoint keeps the shared VAE it draws with too.
        """
        kept = {entry.sha256 for entry in self.entries.values()}
        for entry in self.entries.values():
            vae = self._vae(entry.family)
            if entry.kind == "checkpoint" and not entry.own_vae and vae:
                kept.add(vae.sha256)
        return kept.union(*self._importing.values())

    async def start(
        self, source: Source, version: str, own_vae: bool = False
    ) -> LibraryImport:
        """Starts adding a file, after checking it as `offer` does.

        Args:
            source: Where it is.
            version: Its version's id there.
            own_vae: For an SDXL checkpoint, draw with the VAE in its file.

        Raises:
            problems.ProblemError: It cannot be added (the offer's
                refusal, as a 409), or is already added.
        """
        offer = await self.offer(source, version)
        if offer.refusal is not None:
            raise problems.ProblemError(
                409,
                offer.refusal.code,
                "Cannot be added",
                offer.refusal.detail,
            )
        entry_id = self._entry_id(source, offer)
        if entry_id in self.entries:
            raise problems.ProblemError(
                409,
                "already_added",
                "Already added",
                f"{offer.name} is already in the library.",
            )
        for job in self._imports.values():
            if job.record.entry == entry_id and (
                job.record.status is LibraryImportStatus.RUNNING
            ):
                return job.record
        download, sha256 = await self._file(source, offer)
        if not re.fullmatch(r"[0-9a-f]{64}", sha256):
            raise problems.ProblemError(
                409,
                "no_hash",
                "Cannot be added",
                f"{_NAMES[source]} gives no SHA-256 for this file, so Bloom "
                "cannot check what arrives. Choose another version.",
            )
        if any(sha256 in blobs for blobs in self._importing.values()):
            raise problems.ProblemError(
                409,
                "import_running",
                "Already downloading",
                "Another import is downloading this same file. Wait for it "
                "to finish, then try again.",
            )
        vae = self._vae(offer.family) if offer.kind == "checkpoint" else None
        own_vae = own_vae and vae is not None
        record = LibraryImport(
            id=uuid.uuid4().hex,
            source=source,
            kind=offer.kind,
            version=offer.id,
            entry=entry_id,
            name=offer.name,
            status=LibraryImportStatus.RUNNING,
            bytes_total=(offer.bytes or 0)
            + (0 if own_vae else offer.vae_bytes or 0),
            started_at=_now(),
        )
        job = _Running(record)
        self._imports[record.id] = job
        job.task = asyncio.create_task(
            self._run(job, offer, download, sha256, own_vae)
        )
        return record

    async def _file(
        self, source: Source, offer: LibraryOffer
    ) -> tuple[str, str]:
        """Where an offer's file downloads from, and its SHA-256."""
        if source == "civitai":
            version = await self._json(
                "civitai", f"{CIVITAI}/api/v1/model-versions/{offer.id}"
            )
            files = version.get("files") or []
            main = next((f for f in files if f.get("primary")), None) or (
                files[0] if files else {}
            )
            sha256 = str((main.get("hashes") or {}).get("SHA256", "")).lower()
            return f"{CIVITAI}/api/download/models/{offer.id}", sha256
        repo = offer.id.replace("--", "/", 1)
        model = (
            await self._get(
                "hf", f"{self._hf}/api/models/{repo}", [("blobs", "true")]
            )
        ).json()
        sibling = next(
            (
                s
                for s in model.get("siblings") or []
                if s.get("rfilename") == offer.file
            ),
            None,
        )
        if sibling is None:
            raise _not_found("hf", offer.id)
        revision = str(model.get("sha") or "main")
        path = urllib.parse.quote(str(offer.file))
        return (
            f"{self._hf}/{repo}/resolve/{revision}/{path}",
            str((sibling.get("lfs") or {}).get("sha256", "")).lower(),
        )

    async def close(self) -> None:
        """Cancels every running import."""
        tasks = [job.task for job in self._imports.values() if job.task]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _run(
        self,
        job: _Running,
        offer: LibraryOffer,
        download: str,
        sha256: str,
        own_vae: bool,
    ) -> None:
        record = job.record
        vae = (
            self._vae(offer.family)
            if offer.kind == "checkpoint" and not own_vae
            else None
        )
        # Every way out ends the import: one left running would be handed
        # back on every retry until the manager restarts.
        try:
            self._importing[record.id] = {sha256}
            done = 0
            if vae is not None:
                # First, being small: a failure costs little.
                self._importing[record.id].add(vae.sha256)
                done = self._store.file_missing_bytes(vae)
                await self._download(
                    record,
                    "hf",
                    f"{self._hf}/{vae.hf_repo}/resolve/{vae.revision}/"
                    f"{urllib.parse.quote(vae.path)}",
                    vae.sha256,
                    vae.bytes,
                )
            await self._download(
                record, record.source, download, sha256, offer.bytes or 0, done
            )
            record.stage = "checking"
            entry = await asyncio.to_thread(
                self._check, record, offer, download, sha256, own_vae
            )
        except _FailedError as failure:
            self._discard(sha256)
            self._finish(record, LibraryImportStatus.FAILED, failure.refusal)
            return
        except problems.ProblemError as problem:
            self._finish(
                record,
                LibraryImportStatus.FAILED,
                LibraryRefusal(
                    code=problem.problem.code, detail=problem.problem.detail
                ),
            )
            return
        except (httpx.HTTPError, OSError) as error:
            _LOG.warning("Import of %s failed: %s", record.name, error)
            # The error's name only: its text may hold local paths.
            self._finish(
                record,
                LibraryImportStatus.FAILED,
                LibraryRefusal(
                    code="download_failed",
                    detail=f"The download stopped ({type(error).__name__}). "
                    "Adding it again resumes where it stopped.",
                ),
            )
            return
        except Exception:
            _LOG.exception("Import of %s failed", record.name)
            self._discard(sha256)
            self._finish(
                record,
                LibraryImportStatus.FAILED,
                LibraryRefusal(
                    code="download_failed",
                    detail="Bloom could not add it because of an error of "
                    "its own; the model manager's log says more. Try "
                    "again, or choose another file.",
                ),
            )
            return
        finally:
            self._importing.pop(record.id, None)
        self.entries[entry.id] = entry
        if entry.kind == "checkpoint":
            self._put(entry)
        record.bytes_done = record.bytes_total
        self._finish(record, LibraryImportStatus.COMPLETED, None)

    def _finish(
        self,
        record: LibraryImport,
        status: LibraryImportStatus,
        error: LibraryRefusal | None,
    ) -> None:
        record.status = status
        record.error = error
        record.finished_at = _now()

    def _discard(self, sha256: str) -> None:
        # Never a path from anything but a checked digest.
        if not re.fullmatch(r"[0-9a-f]{64}", sha256):
            return
        if sha256 in {e.sha256 for e in self.entries.values()}:
            return
        for path in (self._store.blob(sha256), self._store.partial(sha256)):
            path.unlink(missing_ok=True)

    async def _download(
        self,
        record: LibraryImport,
        source: Source,
        url: str,
        sha256: str,
        size: int,
        done: int = 0,
    ) -> None:
        """Streams a file into the store, capped and checked.

        Args:
            record: The import, whose progress it moves.
            source: Where the file comes from.
            url: Its address there.
            sha256: Its SHA-256, which names it in the store.
            size: Its size, as the source says; past it, it is refused.
            done: What the import downloaded before this file.
        """
        async with self._store.writing(sha256):
            await self._download_once(record, source, url, sha256, size, done)

    async def _download_once(
        self,
        record: LibraryImport,
        source: Source,
        url: str,
        sha256: str,
        size: int,
        done: int,
    ) -> None:
        blob = self._store.blob(sha256)
        if blob.exists():
            return
        cap = size + _SLACK
        partial = self._store.partial(sha256)
        digest = hashlib.sha256()
        offset = partial.stat().st_size if partial.exists() else 0
        if offset > cap:
            partial.unlink()
            offset = 0
        if offset:
            await asyncio.to_thread(_hash_into, digest, partial)
        headers = {"Range": f"bytes={offset}-"} if offset else {}
        async with self._stream(source, url, headers) as reply:
            if offset and reply.status_code != httpx.codes.PARTIAL_CONTENT:
                digest, offset = hashlib.sha256(), 0
            with partial.open("ab" if offset else "wb") as output:
                async for chunk in reply.aiter_bytes(_CHUNK):
                    offset += len(chunk)
                    if offset > cap:
                        output.close()
                        partial.unlink(missing_ok=True)
                        raise _FailedError(
                            "too_large",
                            f"{_NAMES[source]} sent more than the "
                            f"{_gb(size)} it said the file is, so Bloom "
                            "stopped and threw it away.",
                        )
                    output.write(chunk)
                    digest.update(chunk)
                    record.bytes_done = min(done + offset, record.bytes_total)
        if digest.hexdigest() != sha256:
            partial.unlink(missing_ok=True)
            raise _FailedError(
                "hash_mismatch",
                f"What arrived is not the file {_NAMES[source]} describes "
                "(its SHA-256 differs), so Bloom threw it away. Try again; "
                "if it happens again, the source's file has changed.",
            )
        partial.rename(blob)

    def _check(
        self,
        record: LibraryImport,
        offer: LibraryOffer,
        download: str,
        sha256: str,
        own_vae: bool = False,
    ) -> LibraryEntry:
        """Reads the file's header and decides its family; writes its entry."""
        path = self._store.blob(sha256)
        try:
            header = tensors.read(path)
        except tensors.InvalidFileError as error:
            raise _FailedError(
                "invalid_file",
                f"The file is not a well-formed SafeTensors or GGUF file "
                f"({error}), so Bloom threw it away.",
            ) from error
        if offer.kind == "checkpoint":
            entry = self._checkpoint(
                record, offer, download, sha256, header, own_vae
            )
            self._write(entry)
            return entry
        shape = lora.shape(header)
        family = lora.detect(shape, offer.family)
        claimed = offer.family_name or "another model"
        if family is None:
            raise _FailedError(
                "lora_unrecognized",
                "Bloom cannot tell which model this LoRA was made for from "
                f"its layers (its page says {claimed}), so it cannot check "
                "it fits. Choose another.",
            )
        known = lora.FAMILIES.get(family)
        if known is None or not known.loras:
            name = known.name if known else family
            raise _FailedError(
                "lora_incompatible",
                f"This LoRA was made for {name}"
                + (
                    f", though its page says {claimed}"
                    if family != offer.family
                    else ""
                )
                + f", and Bloom takes no LoRAs for {name}. "
                + (known.why_not if known else ""),
            )
        for model in self.family_models(family):
            for variant in model.variants:
                found = self._fit_on(shape, variant)
                if found is not None and found.coverage < lora.MIN_COVERAGE:
                    raise _FailedError(
                        "lora_incompatible",
                        f"This LoRA changes {found.coverage:.0%} of layers "
                        f"{model.name} has: it was made for another model "
                        f"of the {known.name} family. Choose another.",
                    )
        entry = LibraryEntry(
            id=record.entry,
            name=offer.name,
            creator=offer.creator,
            origin=LibraryOrigin(
                source=record.source,
                id=offer.id,
                url=offer.url,
                download=download,
            ),
            sha256=sha256,
            bytes=path.stat().st_size,
            format=header.format,
            family=family,
            license=offer.license,
            nsfw_level=offer.nsfw_level,
            covers=sorted(shape.covers),
            trained_words=offer.trained_words,
            added_at=_now(),
            trained_on=offer.trained_on,
        )
        self._write(entry)
        self._shapes[entry.sha256] = shape
        return entry

    def _checkpoint(
        self,
        record: LibraryImport,
        offer: LibraryOffer,
        download: str,
        sha256: str,
        header: tensors.Header,
        own_vae: bool,
    ) -> LibraryEntry:
        """A checkpoint's entry, from what its tensors say it is.

        Its tensors decide its family, whatever its source said: the
        source's base model is kept as `trained_on`. Without its family's
        shared VAE on disk (its source named another family), it draws
        with its own.
        """
        claimed = offer.trained_on or offer.family_name or "another model"
        if header.format != "safetensors":
            raise _FailedError(
                "checkpoint_unsupported",
                f"Its file is {header.format.upper()}, which holds a "
                "diffusion model alone. Bloom adds checkpoints as one "
                f"SafeTensors file with their text encoders and VAE. (Its "
                f"page says {claimed}.)",
            )
        found = checkpoint.detect(header)
        if found.code is not None:
            raise _FailedError(
                found.code, f"{found.detail} (Its page says {claimed}.)"
            )
        assert found.family is not None
        if self._prior(found.family) is None:
            name = lora.FAMILIES[found.family].name
            raise _FailedError(
                "family_unmeasured",
                f"Its layers are {name}'s, and this Bloom's catalog has no "
                f"{name} model whose memory was measured. Choose another.",
            )
        vae = self._vae(found.family)
        return LibraryEntry(
            id=record.entry,
            kind="checkpoint",
            name=offer.name,
            creator=offer.creator,
            origin=LibraryOrigin(
                source=record.source,
                id=offer.id,
                url=offer.url,
                download=download,
            ),
            sha256=sha256,
            bytes=self._store.blob(sha256).stat().st_size,
            format="safetensors",
            family=found.family,
            license=offer.license,
            nsfw_level=offer.nsfw_level,
            trained_words=offer.trained_words,
            added_at=_now(),
            trained_on=offer.trained_on,
            own_vae=vae is not None and (own_vae or not self._store.has(vae)),
        )

    def _write(self, entry: LibraryEntry) -> None:
        target = self.directory / f"{entry.id}.yaml"
        temporary = target.with_suffix(".partial")
        temporary.write_text(
            yaml.safe_dump(entry.model_dump(mode="json"), sort_keys=False)
        )
        temporary.rename(target)

    # Entries.

    def out(self, entry: LibraryEntry) -> LibraryEntryOut:
        """An entry as the API shows it."""
        family = lora.FAMILIES.get(entry.family)
        return LibraryEntryOut(
            **entry.model_dump(),
            family_name=family.name if family else entry.family,
            in_use=self.in_use(entry.id),
        )

    def in_use(self, entry_id: str) -> bool:
        """Whether a request holds an entry: waiting for a load, or drawing.

        A checkpoint is in use too while a role is assigned to it or it is
        loaded.
        """
        return (
            self._holds[entry_id] > 0
            or any(self.links.glob(f"*/{entry_id}.*"))
            or bool(self._roles(entry_id))
            or self.loaded(entry_id)
        )

    def _roles(self, entry_id: str) -> list[str]:
        return sorted(
            role
            for role, binding in self._db.bindings().items()
            if binding.variant == entry_id
        )

    def learning(self, variant_id: str) -> bool:
        """Whether a checkpoint's next picture at a full grant is measured."""
        entry = self.entries.get(variant_id)
        return (
            entry is not None
            and entry.kind == "checkpoint"
            and entry.learned_pictures < checkpoint.LEARN_PICTURES
        )

    async def learn(self, entry_id: str, held_mb: int) -> None:
        """Keeps what a checkpoint held drawing a picture at a full grant.

        Its want never drops below the most it was seen to hold plus 10%
        (`checkpoint.memory`).
        """
        entry = self.entries.get(entry_id)
        if entry is None or held_mb <= 0:
            return
        entry = entry.model_copy(
            update={
                "learned_mb": max(entry.learned_mb or 0, held_mb),
                "learned_pictures": entry.learned_pictures + 1,
            }
        )
        self.entries[entry.id] = entry
        self._put(entry)
        await asyncio.to_thread(self._write, entry)

    @contextlib.contextmanager
    def hold(self, entry_ids: list[str]) -> Iterator[None]:
        """Keeps entries from deletion while a request uses them."""
        self._holds.update(entry_ids)
        try:
            yield
        finally:
            self._holds.subtract(entry_ids)

    async def delete(self, entry_id: str, keep_files: set[str]) -> int:
        """Deletes an entry and its file, unless something else uses it.

        The entry and its catalog model go on the event loop, where
        everything else reads them; only the files go in a thread.

        Args:
            entry_id: The entry.
            keep_files: Blobs that stay: catalog variants' files.

        Returns:
            The bytes freed.

        Raises:
            problems.ProblemError: No such entry (404), or it is in use
                (409 `in_use`): a picture is being drawn with it, or, for
                a checkpoint, a role is assigned to it or it is loaded.
        """
        entry = self.entries.get(entry_id)
        if entry is None:
            raise problems.ProblemError(
                404,
                "entry_not_found",
                "Not in the library",
                f"The library has nothing called {entry_id!r}.",
            )
        if roles := self._roles(entry_id):
            raise problems.ProblemError(
                409,
                "in_use",
                "In use",
                f"{entry.name} is assigned to {', '.join(roles)}. Assign "
                "another model there in Models › Assignments, then delete "
                "it.",
            )
        if self.loaded(entry_id):
            raise problems.ProblemError(
                409,
                "in_use",
                "In use",
                f"{entry.name} is loaded. Unload it in Models › Running, "
                "then delete it.",
            )
        if self.in_use(entry_id):
            raise problems.ProblemError(
                409,
                "in_use",
                "In use",
                f"A picture is being drawn with {entry.name}. Try again "
                "when it is done.",
            )
        del self.entries[entry_id]
        self._catalog.drop(entry_id)
        self._bases.pop(entry_id, None)
        self._fits = {
            key: fit
            for key, fit in self._fits.items()
            if entry.sha256 != key[0] and entry_id != key[1]
        }
        others = {e.sha256 for e in self.entries.values()} | keep_files
        return await asyncio.to_thread(
            self._remove, entry, entry.sha256 not in others
        )

    def _remove(self, entry: LibraryEntry, blob_too: bool) -> int:
        """Removes a deleted entry's files; the bytes its blob freed."""
        (self.directory / f"{entry.id}.yaml").unlink(missing_ok=True)
        shutil.rmtree(self._store.models / entry.id, ignore_errors=True)
        if not blob_too:
            return 0
        blob = self._store.blob(entry.sha256)
        try:
            freed = blob.stat().st_size
        except FileNotFoundError:
            return 0
        blob.unlink(missing_ok=True)
        return freed

    # Fit.

    def shape_of(self, entry: LibraryEntry) -> lora.Shape:
        """What an entry's file changes, read once."""
        if entry.sha256 not in self._shapes:
            header = tensors.read(self._store.blob(entry.sha256))
            self._shapes[entry.sha256] = lora.shape(header)
        return self._shapes[entry.sha256]

    def fit(
        self, entry: LibraryEntry, variant: catalog.Variant
    ) -> lora.Fit | None:
        """How an entry fits a variant; None if the variant is not on disk."""
        key = (entry.sha256, variant.id)
        if key not in self._fits:
            found = self._fit_on(self.shape_of(entry), variant)
            if found is None:
                return None
            self._fits[key] = found
        return self._fits[key]

    def _fit_on(
        self, shape: lora.Shape, variant: catalog.Variant
    ) -> lora.Fit | None:
        if variant.id not in self._bases:
            files = [
                file
                for file in variant.source.files
                if file.component in ("model", "diffusion_model")
            ]
            if not files or not all(self._store.has(f) for f in files):
                return None
            try:
                self._bases[variant.id] = [
                    tensors.read(self._store.blob(file.sha256))
                    for file in files
                ]
            except tensors.InvalidFileError as error:
                _LOG.warning("Cannot read %s: %s", variant.id, error)
                return None
        return lora.fit(shape, self._bases[variant.id])

    # Thumbnails.

    async def thumbnail(self, thumbnail_id: str, reveal: bool = False) -> bytes:
        """A result's picture, re-encoded here as WebP.

        Args:
            thumbnail_id: The id a search or offer gave.
            reveal: Whether a picture past PG comes unblurred, because a
                person asked to see it; it is blurred otherwise.

        Raises:
            problems.ProblemError: No result named it since the manager
                started, or it is past the ceiling now (404), or it cannot
                be read.
        """
        found = self._thumbnails.get(thumbnail_id)
        # Checked on every call: the ceiling may have been lowered since.
        if found is None or found[1] & ~LEVELS[self.settings().max_level]:
            raise problems.ProblemError(
                404,
                "thumbnail_not_found",
                "No such picture",
                "This picture is no longer known; search again.",
            )
        url, level = found
        blur = level != _PG and not reveal
        if (thumbnail_id, blur) in self._encoded:
            return self._encoded[thumbnail_id, blur]
        raw = bytearray()
        try:
            async with (
                self._fetching,
                asyncio.timeout(_FETCH_SECONDS),
                self._stream("civitai", url, {}, keyless=True) as reply,
            ):
                async for chunk in reply.aiter_bytes(_CHUNK):
                    raw += chunk
                    if len(raw) > _THUMBNAIL_BYTES:
                        raise _picture_unreadable()
        except TimeoutError as error:
            raise _source_error(
                "civitai", "took too long to send a picture"
            ) from error
        async with self._decoding:
            encoded = await asyncio.to_thread(_encode, bytes(raw), blur)
        if len(self._encoded) >= _THUMBNAILS_KEPT:
            self._encoded.pop(next(iter(self._encoded)))
        self._encoded[thumbnail_id, blur] = encoded
        return encoded

    # HTTP.

    async def _json(
        self,
        source: Source,
        url: str,
        params: list[tuple[str, str | int]] | None = None,
    ) -> dict:
        reply = await self._get(source, url, params)
        try:
            data = reply.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            raise _source_error(source, "answered with something unreadable")
        return data

    async def _get(
        self,
        source: Source,
        url: str,
        params: list[tuple[str, str | int]] | None = None,
    ) -> httpx.Response:
        async with self._stream(
            source, url, {}, params=params, timeout=_METADATA_TIMEOUT
        ) as reply:
            try:
                await reply.aread()
            except httpx.HTTPError as error:
                raise _unreachable(source, error) from error
        return reply

    @contextlib.asynccontextmanager
    async def _stream(
        self,
        source: Source,
        url: str,
        headers: dict[str, str],
        *,
        params: list[tuple[str, str | int]] | None = None,
        keyless: bool = False,
        timeout: httpx.Timeout | None = None,
    ) -> AsyncIterator[httpx.Response]:
        """A response, following redirects by hand.

        A key goes only to the host it is for, over https, never along a
        redirect to another (Civitai's files live on a storage service's
        host). A redirect is followed only over https and never to this
        machine or its network: the sources send files from CDNs whose
        hosts change, so the rule is on the address, not a list of names.
        It is checked on the name, then on the address actually connected
        to, so a name that resolves there, or comes to (DNS rebinding), is
        refused too. The first request is Bloom's own: a source's address
        an admin set, or a Civitai picture.

        Raises:
            problems.ProblemError: The source cannot be reached, refuses,
                asks to slow down, or has no such thing.
        """
        keys = {} if keyless else self._keys()
        # A file's download reads for as long as it takes; metadata does not.
        limits = {"timeout": timeout} if timeout else {}
        request = self._client.build_request(
            "GET", url, params=params, headers=headers, **limits
        )
        for hop in range(_REDIRECTS + 1):
            host = request.url.host
            if request.url.scheme == "https" and host in keys:
                request.headers["Authorization"] = f"Bearer {keys[host]}"
            else:
                request.headers.pop("Authorization", None)
            try:
                reply = await self._client.send(
                    request, stream=True, follow_redirects=False
                )
            except httpx.HTTPError as error:
                raise _unreachable(source, error) from error
            if hop and _private_peer(reply):
                await reply.aclose()
                raise _source_error(source, "redirected somewhere unsafe")
            if reply.is_redirect and "location" in reply.headers:
                await reply.aclose()
                location = request.url.join(reply.headers["location"])
                if location.scheme != "https" or _private(location.host):
                    raise _source_error(source, "redirected somewhere unsafe")
                request = self._client.build_request(
                    "GET",
                    location,
                    headers={
                        k: v
                        for k, v in request.headers.items()
                        if k.lower() in ("range", "user-agent", "accept")
                    },
                    **limits,
                )
                continue
            try:
                if reply.is_error:
                    await reply.aread()
                    raise _source_problem(source, reply, url)
                yield reply
            finally:
                await reply.aclose()
            return
        raise _source_error(source, "redirected too many times")


def _private(host: str) -> bool:
    """Whether a host names this machine or a private network.

    An address spelt as the system resolver also reads it (`2130706433`,
    `0x7f000001`, `127.1`) counts as private whatever it is: no source
    links to one.
    """
    host = host.rstrip(".").lower()
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        try:
            socket.inet_aton(host)
        except OSError:
            return False
        return True
    return not address.is_global


def _private_peer(reply: httpx.Response) -> bool:
    """Whether a reply came from this machine or a private network."""
    stream = reply.extensions.get("network_stream")
    peer = stream.get_extra_info("server_addr") if stream else None
    if not peer:
        return False
    return not ipaddress.ip_address(peer[0]).is_global


class _FailedError(Exception):
    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.refusal = LibraryRefusal(code=code, detail=detail)


def _cipher(secret_key: str) -> aead.AESGCM:
    digest = hashlib.sha256(f"bloom-library:{secret_key}".encode())
    return aead.AESGCM(digest.digest())


def _offered(family: str | None, kind: Kind) -> list[lora.Family]:
    """The families a search looks in: one, or every one Bloom takes."""
    if family is None:
        return [each for each in lora.FAMILIES.values() if _takes(each, kind)]
    found = lora.FAMILIES.get(family)
    if found is None:
        raise problems.ProblemError(
            404,
            "family_not_found",
            "Unknown family",
            f"Bloom knows no model family {family!r}.",
        )
    if not _takes(found, kind):
        refusal = _family_refusal(found, kind)
        assert refusal is not None
        raise problems.ProblemError(
            400,
            "family_unsupported",
            f"No {_KINDS[kind]} for this family",
            refusal.detail,
        )
    return [found]


def _takes(family: lora.Family, kind: Kind) -> bool:
    return family.checkpoints if kind == "checkpoint" else family.loras


def _check_supported(search: LibrarySearch) -> None:
    """Refuses an order or filter the source does not have."""
    lacks = None
    if search.sort not in _SORTS[search.source]:
        lacks = f"sort by {search.sort}"
    elif search.source == "hf" and search.period != "all":
        lacks = "count over a period"
    elif search.source == "hf" and search.lora_type:
        lacks = "tell kinds of LoRA apart"
    elif search.source == "hf" and search.kind == "checkpoint":
        lacks = "tell single-file checkpoints from other files"
    elif search.kind == "checkpoint" and search.lora_type:
        lacks = "filter checkpoints by a kind of LoRA"
    elif search.source == "hf" and search.rating:
        lacks = "filter by rating: it rates nothing"
    if lacks:
        raise problems.ProblemError(
            400,
            "filter_unsupported",
            "Not on this source",
            f"{_NAMES[search.source]} cannot {lacks}. Choose another order "
            "or filter, or search the other source.",
        )


def _check_rating(search: LibrarySearch, ceiling: Level) -> None:
    """Refuses a rating past the admin's ceiling, never widening it."""
    past = [
        level
        for level in search.rating or []
        if _RATING[level] & ~LEVELS[ceiling]
    ]
    if past:
        raise problems.ProblemError(
            400,
            "rating_above_ceiling",
            "Past the ceiling",
            f"The library shows nothing rated past {_LEVEL_NAMES[ceiling]}, "
            f"so it cannot search for {_LEVEL_NAMES[past[0]]}. An admin can "
            "raise the ceiling in Models › Find › Settings.",
        )


def _family_refusal(
    family: lora.Family | None, kind: Kind = "lora"
) -> LibraryRefusal | None:
    if family is None:
        detail = (
            "It is a checkpoint of a model Bloom does not run from a "
            "checkpoint. Bloom adds SD 1.5 and SDXL checkpoints (Pony, "
            "Illustrious and NoobAI among them)."
            if kind == "checkpoint"
            else "It was made for a model Bloom has no LoRAs for."
        )
        return LibraryRefusal(code="family_unsupported", detail=detail)
    if _takes(family, kind):
        return None
    if kind == "checkpoint":
        return LibraryRefusal(
            code="family_unsupported",
            detail=f"It is a {family.name} checkpoint, and Bloom adds no "
            f"{family.name} checkpoints. {family.why_no_checkpoints}",
        )
    return LibraryRefusal(
        code="family_unsupported",
        detail=f"It was made for {family.name}, and Bloom takes no "
        f"LoRAs for {family.name}. {family.why_not}",
    )


def _too_mature() -> LibraryRefusal:
    return LibraryRefusal(
        code="too_mature",
        detail="It is more mature than this Bloom allows. An admin sets "
        "the limit in Models › Find › Settings.",
    )


def _civitai_refusal(  # noqa: PLR0911 (one refusal per rule)
    model: dict,
    version: dict,
    main: dict,
    family: lora.Family | None,
    level: int,
    settings: LibrarySettings,
    kind: Kind = "lora",
) -> LibraryRefusal | None:
    """Why Bloom cannot add a Civitai version, if it cannot."""
    if model.get("type") not in (*_LORA_TYPES, _CHECKPOINT):
        named = str(model.get("type") or "this kind of file").lower()
        return LibraryRefusal(
            code="kind_unsupported",
            detail=f"It is a {named}. Bloom adds LoRAs and checkpoints only.",
        )
    if model.get("mode") or version.get("status") not in (None, "Published"):
        return LibraryRefusal(
            code="version_unavailable",
            detail="Its creator or Civitai has archived or taken it down.",
        )
    if version.get("usageControl") not in (None, "Download") or version.get(
        "earlyAccessConfig"
    ):
        return LibraryRefusal(
            code="not_downloadable",
            detail="Civitai does not offer it for download yet.",
        )
    if model.get("minor") and level & ~_PG13:
        return LibraryRefusal(
            code="minor_mature",
            detail="It depicts a minor and is rated past PG-13. Bloom "
            "never adds it.",
        )
    if level & ~LEVELS[settings.max_level]:
        return _too_mature()
    if model.get("poi") and not settings.allow_real_people:
        return LibraryRefusal(
            code="real_person",
            detail="It depicts a real person. An admin can allow models of "
            "real people in Models › Find › Settings.",
        )
    if (main.get("metadata") or {}).get("format") not in _FORMATS:
        return LibraryRefusal(
            code="unsafe_format",
            detail="Its file is not SafeTensors or GGUF. Bloom never adds "
            "pickle files (.ckpt, .pt), which can run code.",
        )
    if (
        main.get("pickleScanResult") != "Success"
        or main.get("virusScanResult") != "Success"
    ):
        return LibraryRefusal(
            code="scan_failed",
            detail="Civitai's scans of its file did not pass, or have not "
            "run yet.",
        )
    if kind == "checkpoint":
        return _checkpoint_refusal(version, main, family)
    return _family_refusal(family)


def _checkpoint_refusal(
    version: dict, main: dict, family: lora.Family | None
) -> LibraryRefusal | None:
    """Why Bloom cannot add a checkpoint, as its source describes it."""
    if (main.get("metadata") or {}).get("format") != "SafeTensor":
        return LibraryRefusal(
            code="checkpoint_unsupported",
            detail="Its file is GGUF, which holds a diffusion model alone. "
            "Bloom adds checkpoints as one SafeTensors file with their "
            "text encoders and VAE.",
        )
    refused = _family_refusal(family, "checkpoint")
    if refused is not None:
        return refused
    built = version.get("baseModelType")
    if built not in _STANDARD:
        what = {
            "Inpainting": "an inpainting checkpoint, which repaints a "
            "picture under a mask",
            "Refiner": "a refiner, which only finishes another model's picture",
        }.get(str(built), f"a {str(built).lower()} checkpoint")
        return LibraryRefusal(
            code="checkpoint_unsupported",
            detail=f"It is {what}. Bloom adds checkpoints that draw from a "
            "prompt.",
        )
    if main.get("type") not in _WHOLE_FILE:
        return LibraryRefusal(
            code="checkpoint_unsupported",
            detail="Its file holds the diffusion model alone, without the "
            "text encoders and VAE it needs. Bloom adds checkpoints with "
            "all three in one file.",
        )
    return None


def _civitai_terms(model: dict) -> list[str]:
    """Civitai's four licence flags, in words."""
    selling = model.get("allowCommercialUse") or []
    if isinstance(selling, str):
        selling = [selling]
    terms = [
        "You need not credit its creator."
        if model.get("allowNoCredit")
        else "Credit its creator when you share what you make with it.",
        _SELL
        if "Image" in selling
        else "You may not sell pictures you make with it.",
    ]
    if model.get("allowDerivatives"):
        terms.append(
            "You may share changed versions of it"
            + (
                "."
                if model.get("allowDifferentLicense")
                else ", under these same terms."
            )
        )
    else:
        terms.append("You may not share changed versions of it.")
    return terms


def _slug(name: str | None) -> str:
    """A creator's name as a catalog id: lower case, `-` for the rest."""
    return re.sub(r"[^a-z0-9._-]+", "-", (name or "").lower()).strip("-._")


def _spdx_words(terms: catalog.License) -> str:
    name = terms.spdx.removeprefix("LicenseRef-")
    if terms.commercial:
        return f"{name}, commercial use allowed"
    return f"{name}, not for commercial use"


def _top(level: int) -> int:
    """The bit of the most mature level in a Civitai level."""
    return 1 << (level.bit_length() - 1) if level else 0


def _rated(level: object) -> int:
    """A Civitai level; one not rated yet (0 or none) counts as R."""
    return int(level or 0) or _R


def _listed(level: object) -> int:
    """A Civitai model's level, its bit past XXX counted as XXX.

    Civitai sets that bit on every model its maker marks mature and still
    lists the model; only a picture carrying it is never shown.
    """
    rated = _rated(level)
    return rated & _XXX_MASK | (_XXX if rated & ~_XXX_MASK else 0)


def _hf_level(tags: list[str]) -> int:
    return 8 if "not-for-all-audiences" in tags else _PG


def _hf_bases(tags: list[str]) -> list[str]:
    """The repositories a Hugging Face LoRA says it adapts."""
    return [
        tag.removeprefix("base_model:adapter:")
        for tag in tags
        if tag.startswith("base_model:adapter:")
    ]


def _hf_family(
    tags: list[str], families: list[lora.Family]
) -> lora.Family | None:
    bases = set(_hf_bases(tags))
    return next((f for f in families if bases & set(f.hf)), None)


def _next_cursor(reply: httpx.Response) -> str | None:
    link = reply.links.get("next", {}).get("url")
    if not link:
        return None
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(link).query)
    return (query.get("cursor") or [None])[0]


def _count(value: object) -> int | None:
    """A source's count, or None for anything that is not one."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _when(value: object) -> datetime.datetime | None:
    """A source's timestamp, or None for anything that is not one."""
    if not isinstance(value, str):
        return None
    try:
        found = datetime.datetime.fromisoformat(value)
    except ValueError:
        return None
    return found if found.tzinfo else found.replace(tzinfo=datetime.UTC)


def _kib(size: object) -> int | None:
    if not isinstance(size, int | float) or size <= 0:
        return None
    return math.ceil(size * 1024)


def _words(words: object) -> list[str]:
    if not isinstance(words, list):
        return []
    found = [str(w).strip()[:200] for w in words if str(w).strip()]
    return found[:20]


def _gb(size: int) -> str:
    return f"{max(size, 0) / 1e9:.1f} GB"


def _encode(raw: bytes, blur: bool) -> bytes:
    try:
        with Image.open(io.BytesIO(raw), formats=("JPEG", "PNG", "WEBP")) as it:
            if it.width * it.height > _THUMBNAIL_PIXELS:
                raise _picture_unreadable()
            picture = it.convert("RGB")
    except (OSError, ValueError, Image.DecompressionBombError) as error:
        raise _picture_unreadable() from error
    picture.thumbnail((_THUMBNAIL_SIDE, _THUMBNAIL_SIDE))
    if blur:
        picture = picture.filter(ImageFilter.GaussianBlur(_BLUR))
    out = io.BytesIO()
    picture.save(out, format="WEBP", quality=80)
    return out.getvalue()


def _picture_unreadable() -> problems.ProblemError:
    return problems.ProblemError(
        502,
        "thumbnail_unreadable",
        "Picture unreadable",
        "The source sent a picture Bloom cannot read.",
    )


def _not_found(source: Source, version: str) -> problems.ProblemError:
    return problems.ProblemError(
        404,
        "not_found",
        "Not found",
        f"{_NAMES[source]} has nothing called {version!r}; it may have "
        "been removed.",
    )


def _unreachable(source: Source, error: Exception) -> problems.ProblemError:
    return problems.ProblemError(
        502,
        "source_unreachable",
        "Source unreachable",
        f"Bloom could not reach {_NAMES[source]} ({type(error).__name__}). "
        "Check this machine's internet connection, then try again.",
    )


def _source_error(source: Source, what: str) -> problems.ProblemError:
    return problems.ProblemError(
        502,
        "source_error",
        "Source failed",
        f"{_NAMES[source]} {what}. Try again later.",
    )


def _source_problem(
    source: Source, reply: httpx.Response, url: str
) -> problems.ProblemError:
    """A source's error answer, as a problem for people."""
    name = _NAMES[source]
    if reply.status_code == httpx.codes.TOO_MANY_REQUESTS:
        wait = _retry_after(reply)
        return problems.ProblemError(
            429,
            "source_rate_limited",
            "Source busy",
            f"{name} asks Bloom to slow down. Try again in {wait} seconds.",
            headers={"Retry-After": str(wait)},
        )
    if reply.status_code in (httpx.codes.UNAUTHORIZED, httpx.codes.FORBIDDEN):
        return problems.ProblemError(
            409,
            "key_required",
            "Key required",
            f"{name} wants a key for this. An admin can add one in Models › "
            "Find › Settings.",
        )
    if reply.status_code == httpx.codes.NOT_FOUND:
        return problems.ProblemError(
            404,
            "not_found",
            "Not found",
            f"{name} has no such thing; it may have been removed.",
        )
    del url  # Never said: it may carry a signed address.
    return _source_error(source, f"answered {reply.status_code}")


def _retry_after(reply: httpx.Response) -> int:
    """Seconds to wait: `Retry-After`, or Hugging Face's `RateLimit` `t`."""
    window = re.search(r"\bt=(\d+)", reply.headers.get("ratelimit", ""))
    for value in (
        reply.headers.get("retry-after", "").strip(),
        window.group(1) if window else "",
    ):
        if value.isdigit():
            return max(1, min(int(value), _MAX_WAIT))
    return _DEFAULT_WAIT


def _hash_into(digest: "hashlib._Hash", path: pathlib.Path) -> None:
    with path.open("rb") as source:
        while chunk := source.read(_CHUNK):
            digest.update(chunk)


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)
