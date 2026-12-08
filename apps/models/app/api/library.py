"""Library endpoints: finding LoRAs and checkpoints, and adding them."""

import asyncio
from typing import Annotated

import fastapi

from app import library
from app import problems
from app.api import deps
from app.api import storage

router = fastapi.APIRouter(prefix="/library", tags=["library"])

_SOURCE_ERRORS = problems.responses(400, 404, 409, 429, 502)
_Thumbnail = Annotated[str, fastapi.Path(pattern=r"^[0-9a-f]{32}$")]
_Version = Annotated[str, fastapi.Path(max_length=200)]


@router.get("/search", responses=_SOURCE_ERRORS)
async def search_library(
    rt: deps.Runtime,
    search: Annotated[library.LibrarySearch, fastapi.Query()],
) -> library.LibraryPage:
    """Searches a source for LoRAs or checkpoints Bloom could add, by page.

    Only what is made for families Bloom takes it for is asked for, and
    what the admin's settings leave out (mature content, real people) is
    never listed: filters only narrow it. Checkpoints are found on Civitai
    only, single-file SD 1.5 and SDXL ones that draw from a prompt. An
    order or filter the source lacks is refused (`filter_unsupported`), and
    a `rating` past the admin's ceiling (`rating_above_ceiling`). A page
    asks the source up to three times, until it has 20 results. A key the
    admin set goes with the request, to its own host.
    """
    return await rt.library.search(search)


@router.get("/sources/{source}/versions/{version_id}", responses=_SOURCE_ERRORS)
async def get_library_version(
    source: library.Source, version_id: _Version, rt: deps.Runtime
) -> library.LibraryOffer:
    """Says what a file is before anything downloads, and if Bloom can add it.

    Its licence in words, what it costs on disk and leaves free, the family
    it was made for and its trigger words; for a checkpoint, how it would
    draw and the shared VAE it would download beside it. `refusal` says why
    Bloom cannot add it, when it cannot.
    """
    return await rt.library.offer(source, version_id)


@router.post("/imports", status_code=202, responses=_SOURCE_ERRORS)
async def create_library_import(
    body: library.LibraryImportIn, rt: deps.Runtime
) -> library.LibraryImport:
    """Starts adding a file to the library; follow it on `GET /library/imports`.

    Refused, with the offer's reason, when it cannot be added. The file is
    downloaded no further than its stated size, its SHA-256 checked, its
    header read and its family decided from its own layers before it is
    added; a file that fails any of these is thrown away. A checkpoint
    becomes a catalog model, which roles can be assigned to.
    """
    return await rt.library.start(body.source, body.id, body.own_vae)


@router.get("/imports")
def list_library_imports(rt: deps.Runtime) -> list[library.LibraryImport]:
    """Lists this run's imports, newest first, with their progress."""
    return rt.library.imports()


@router.get("/entries")
def list_library_entries(rt: deps.Runtime) -> list[library.LibraryEntryOut]:
    """Lists what was added to the library, newest first."""
    entries = sorted(
        rt.library.entries.values(), key=lambda e: e.added_at, reverse=True
    )
    return [rt.library.out(entry) for entry in entries]


@router.delete(
    "/entries/{entry_id}",
    status_code=204,
    responses=problems.responses(404, 409),
)
async def delete_library_entry(
    entry_id: library.EntryId, rt: deps.Runtime
) -> None:
    """Deletes an entry and its file; refused while it is in use.

    In use: a picture is being drawn with it, or, for a checkpoint, a role
    is assigned to it or it is loaded.
    """
    keep = storage.catalog_files(rt)
    await asyncio.to_thread(rt.library.delete, entry_id, keep)


@router.get("/settings")
def get_library_settings(rt: deps.Runtime) -> library.LibrarySettingsOut:
    """The admin's settings, which keys are set and the families.

    Keys are never shown. Each family says whether Bloom takes LoRAs and
    checkpoints of it, and why not when it does not.
    """
    return rt.library.settings_out()


@router.patch("/settings", responses=problems.responses(409))
def update_library_settings(
    body: library.LibrarySettingsIn, rt: deps.Runtime
) -> library.LibrarySettingsOut:
    """Changes the settings; what is left out stays.

    A key is kept encrypted and never shown again; an empty one removes it.
    """
    return rt.library.update(body)


@router.get(
    "/thumbnails/{thumbnail_id}",
    response_class=fastapi.Response,
    responses={
        200: {"content": {"image/webp": {}}},
        **problems.responses(404, 429, 502),
    },
)
async def get_library_thumbnail(
    thumbnail_id: _Thumbnail, rt: deps.Runtime, reveal: bool = False
) -> fastapi.Response:
    """A search result's picture, fetched and re-encoded here as WebP.

    Past PG it is blurred unless `reveal` is set, as when a person clicks
    to see it; past the admin's ceiling it is not served at all. Only
    pictures a search or offer named since the manager started are known.
    """
    data = await rt.library.thumbnail(thumbnail_id, reveal)
    return fastapi.Response(
        data,
        media_type="image/webp",
        headers={"Cache-Control": "private, max-age=86400"},
    )
