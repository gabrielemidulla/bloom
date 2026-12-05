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
    """Reports disk usage per variant and what reclaiming would free."""
    sizes = rt.store.sizes()
    keep = _referenced(rt)
    kept_files = _files(rt, keep)
    variants = []
    for model in rt.catalog.models.values():
        for variant in model.variants:
            present = [f for f in variant.source.files if f.sha256 in sizes]
            if not present:
                continue
            variants.append(
                schemas.StoredVariant(
                    model=model.id,
                    variant=variant.id,
                    bytes=sum(sizes[f.sha256] for f in present),
                    complete=rt.store.missing_bytes(variant) == 0,
                    roles=sorted(
                        role
                        for role, binding in rt.state.bindings().items()
                        if binding.variant == variant.id
                    ),
                    reclaimable=variant.id not in keep,
                )
            )
    disk = shutil.disk_usage(rt.store.root)
    active = rt.downloader.active_files()
    return schemas.StorageOut(
        disk_total_bytes=disk.total,
        disk_free_bytes=disk.free,
        used_bytes=sum(sizes.values()),
        partial_bytes=sum(
            size for name, size in sizes.items() if name.endswith(".partial")
        ),
        reclaimable_bytes=sum(
            size
            for name, size in sizes.items()
            if name.removesuffix(".partial") not in kept_files | active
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
