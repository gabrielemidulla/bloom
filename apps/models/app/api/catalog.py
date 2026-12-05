"""Catalog, hardware and planning endpoints."""

import fastapi

from app import hardware
from app import resolve
from app import schemas
from app.api import deps

router = fastapi.APIRouter(tags=["catalog"])


@router.get("/catalog")
def get_catalog(rt: deps.Runtime) -> schemas.CatalogOut:
    """Lists every model Bloom can download, and which variants it has."""
    models = list(rt.catalog.models.values())
    return schemas.CatalogOut(
        models=models,
        roles=rt.catalog.roles,
        downloaded=[
            variant.id
            for model in models
            for variant in model.variants
            if rt.store.missing_bytes(variant) == 0
        ],
    )


@router.get("/hardware")
def get_hardware(rt: deps.Runtime) -> hardware.Hardware:
    """Describes this machine and the memory Bloom may use on each device."""
    return rt.hardware


@router.post("/plan")
def plan_slots(body: schemas.PlanIn, rt: deps.Runtime) -> schemas.PlanOut:
    """Resolves slots without changing anything (a dry run).

    Says per slot what would run, where, how much must be downloaded, and its
    license, or why nothing fits.
    """
    facts = rt.facts()
    slots = [resolve.resolve(facts, slot) for slot in body.slots]
    missing: dict[str, int] = {}
    for slot in slots:
        found = rt.catalog.variant(slot.variant or "")
        if found is None:
            continue
        for file in found[1].source.files:
            if not rt.store.has(file):
                missing[file.sha256] = file.bytes
    return schemas.PlanOut(
        slots=slots,
        download_bytes=sum(missing.values()),
        satisfied=all(slot.status == "ok" for slot in slots if slot.required),
    )
