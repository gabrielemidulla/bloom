"""Download endpoints."""

import fastapi

from app import problems
from app import schemas
from app import store
from app.api import deps

router = fastapi.APIRouter(prefix="/downloads", tags=["downloads"])


@router.post(
    "",
    status_code=fastapi.status.HTTP_202_ACCEPTED,
    responses=problems.responses(404),
)
async def create_download(
    body: schemas.DownloadIn, rt: deps.Runtime
) -> store.Download:
    """Starts downloading a variant (or returns its running download).

    Progress arrives as `download.*` events on `GET /events`. A variant whose
    files are all present completes at once.
    """
    found = rt.catalog.variant(body.variant)
    if found is None:
        raise problems.ProblemError(
            404,
            "variant_not_found",
            "Unknown variant",
            f"No catalog variant is called {body.variant!r}; see GET /catalog.",
        )
    model, variant = found
    if model.origin is not None and any(
        not file.hf_repo and not rt.store.has(file)
        for file in variant.source.files
    ):
        # Only an import fetches a library file: it checks what arrives.
        raise problems.ProblemError(
            409,
            "entry_file_missing",
            "File missing",
            f"{model.name}'s file is no longer on disk. Delete it in Models "
            "› Find, then add it again.",
        )
    return rt.downloader.start(model, variant)


@router.get("")
def list_downloads(rt: deps.Runtime) -> list[store.Download]:
    """Lists the downloads since the service started, newest first."""
    return rt.downloader.list()


@router.delete("/{download_id}", responses=problems.responses(404))
async def cancel_download(download_id: str, rt: deps.Runtime) -> store.Download:
    """Cancels a running download or forgets a finished one.

    A cancelled download keeps its partial files, so starting it again
    resumes; `POST /storage/reclaim` deletes them.
    """
    download = await rt.downloader.cancel(download_id)
    if download is None:
        raise problems.ProblemError(
            404,
            "download_not_found",
            "Unknown download",
            f"No download has id {download_id!r}.",
        )
    return download
