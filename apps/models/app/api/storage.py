"""Storage endpoints: disk usage and reclaiming unbound models."""

import asyncio
import shutil

import fastapi

from app import runtime
from app import schemas
from app.api import deps

router = fastapi.APIRouter(prefix="/storage", tags=["storage"])


@router.get("")
def get_storage(rt: deps.Runtime) -> schemas.StorageOut:
    """Reports disk usage per variant and what reclaiming would free.

    A variant not fully downloaded is listed with the files only it has: one
    whose files on disk all belong to complete variants takes no space.
    """
    sizes = rt.store.sizes()
    keep = _referenced(rt)
    active = rt.downloader.active_files()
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

    Kept: variants bound to a role or loaded, and running downloads.
    Everything else in the store goes, unfinished downloads included.
    """
    keep = _referenced(rt)
    files = _files(rt, keep) | rt.downloader.active_files()
    freed, removed = await asyncio.to_thread(rt.store.reclaim, keep, files)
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


def _files(rt: runtime.Runtime, variants: set[str]) -> set[str]:
    files = set()
    for variant_id in variants:
        found = rt.catalog.variant(variant_id)
        if found:
            files |= {file.sha256 for file in found[1].source.files}
    return files
