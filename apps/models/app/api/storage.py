"""Storage endpoints: disk usage and reclaiming unbound models."""

import asyncio
import shutil

import fastapi

from app import problems
from app import runtime
from app import schemas
from app import store
from app.api import deps

router = fastapi.APIRouter(prefix="/storage", tags=["storage"])


@router.get("")
def get_storage(rt: deps.Runtime) -> schemas.StorageOut:
    """Reports disk use per variant, what deleting it frees, and reclaiming.

    A variant not fully downloaded is listed with the files only it has: one
    whose files on disk all belong to complete variants takes no space. Each
    says what deleting it would free (`frees_bytes`), which is nothing where
    another complete variant uses the same files (the windows of one model).
    """
    sizes = rt.store.sizes()
    keep = _referenced(rt)
    active = _active(rt)
    kept_files = _files(rt, keep) | active
    stored = [
        (model, variant, rt.store.missing_bytes(variant) == 0)
        for model in rt.catalog.models.values()
        for variant in model.variants
    ]
    complete_names = {
        file.sha256
        for _, variant, complete in stored
        if complete
        for file in variant.source.files
    }
    partial_names: set[str] = set()
    kept_by_others = {
        variant.id: {
            file.sha256
            for _, other, other_complete in stored
            if other_complete and other.id != variant.id
            for file in other.source.files
        }
        | _files(rt, keep - {variant.id})
        | active
        for _, variant, _ in stored
    }
    variants = []
    for model, variant, complete in stored:
        names = {
            name
            for file in variant.source.files
            for name in (file.sha256, f"{file.sha256}.partial")
            if name in sizes
        }
        if not complete:
            names -= complete_names
            partial_names |= names
        if not names:
            continue
        variants.append(
            schemas.StoredVariant(
                model=model.id,
                variant=variant.id,
                bytes=sum(sizes[name] for name in names),
                frees_bytes=sum(
                    sizes[name]
                    for name in names
                    if name.removesuffix(".partial")
                    not in kept_by_others[variant.id]
                ),
                complete=complete,
                roles=sorted(
                    role
                    for role, binding in rt.state.bindings().items()
                    if binding.variant == variant.id
                ),
                # A running download keeps its files, so it is not.
                reclaimable=variant.id not in keep
                and not any(f.sha256 in active for f in variant.source.files),
            )
        )
    disk = shutil.disk_usage(rt.store.root)
    return schemas.StorageOut(
        disk_total_bytes=disk.total,
        disk_free_bytes=disk.free,
        used_bytes=sum(sizes.values()),
        partial_bytes=sum(sizes[name] for name in partial_names),
        reclaimable_bytes=sum(
            size
            for name, size in sizes.items()
            if name.removesuffix(".partial") not in kept_files
        ),
        variants=variants,
    )


@router.post("/reclaim")
async def reclaim_storage(rt: deps.Runtime) -> schemas.ReclaimOut:
    """Deletes what no role references (mark and sweep).

    Kept: variants bound to a role or loaded, running downloads, and the
    library's LoRAs (deleted only from the library).
    Everything else in the store goes, unfinished downloads included.
    """
    keep = _referenced(rt)
    files = _files(rt, keep) | _active(rt)
    freed, removed = await asyncio.to_thread(rt.store.reclaim, keep, files)
    return schemas.ReclaimOut(freed_bytes=freed, removed_files=removed)


@router.delete("/{variant_id}", responses=problems.responses(404, 409))
async def delete_stored_variant(
    variant_id: str, rt: deps.Runtime
) -> schemas.ReclaimOut:
    """Deletes one variant's files: a downloaded model, or a partial one.

    Refused while a role is bound to it, it is loaded or it is downloading.
    Files another downloaded variant shares stay. Its finished downloads
    are forgotten, so it reads as never downloaded. A checkpoint added from
    the library is deleted from the library, as `DELETE
    /library/entries/{entry_id}` does.
    """
    found = rt.catalog.variant(variant_id)
    if found is None:
        raise problems.ProblemError(
            404,
            "variant_not_found",
            "Unknown variant",
            f"No catalog variant is called {variant_id!r}; see GET /catalog.",
        )
    model, variant = found
    roles = sorted(
        role
        for role, binding in rt.state.bindings().items()
        if binding.variant == variant_id
    )
    if roles:
        raise problems.ProblemError(
            409,
            "variant_in_use",
            "Model in use",
            f"{model.name} is assigned to {', '.join(roles)}. Assign "
            "another model there first, then remove it.",
        )
    if rt.scheduler.get(variant_id) is not None:
        raise problems.ProblemError(
            409,
            "variant_loaded",
            "Model loaded",
            f"{model.name} is loaded. Unload it first, then remove it.",
        )
    downloads = [d for d in rt.downloader.list() if d.variant == variant_id]
    if any(d.status is store.DownloadStatus.RUNNING for d in downloads):
        raise problems.ProblemError(
            409,
            "variant_downloading",
            "Model downloading",
            f"{model.name} is downloading. Cancel the download first.",
        )
    if model.origin is not None:
        freed = await asyncio.to_thread(
            rt.library.delete, model.origin.entry, catalog_files(rt)
        )
        return schemas.ReclaimOut(
            freed_bytes=freed, removed_files=int(freed > 0)
        )
    others = {
        other.id
        for other_model in rt.catalog.models.values()
        for other in other_model.variants
        if other.id != variant_id and rt.store.missing_bytes(other) == 0
    }
    keep = _files(rt, others | _referenced(rt)) | _active(rt)
    freed, removed = await asyncio.to_thread(rt.store.remove, variant, keep)
    for download in downloads:
        await rt.downloader.cancel(download.id)
    return schemas.ReclaimOut(freed_bytes=freed, removed_files=removed)


def _referenced(rt: runtime.Runtime) -> set[str]:
    """Marks the variants to keep: bound to a role, or loaded."""
    bound = {
        binding.variant
        for binding in rt.state.bindings().values()
        if binding.variant
    }
    loaded = {instance.key for instance in rt.scheduler.instances()}
    return bound | loaded


def catalog_files(rt: runtime.Runtime) -> set[str]:
    """Every file the catalog's own variants name: no library entry's."""
    return {
        file.sha256
        for model in rt.catalog.models.values()
        if model.origin is None
        for variant in model.variants
        for file in variant.source.files
    }


def _active(rt: runtime.Runtime) -> set[str]:
    """Files to keep whatever is bound: downloads, the library's."""
    return rt.downloader.active_files() | rt.library.active_files()


def _files(rt: runtime.Runtime, variants: set[str]) -> set[str]:
    files = set()
    for variant_id in variants:
        found = rt.catalog.variant(variant_id)
        if found:
            files |= {file.sha256 for file in found[1].source.files}
    return files
