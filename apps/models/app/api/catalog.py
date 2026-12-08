"""Catalog, hardware and planning endpoints."""

import fastapi

from app import catalog
from app import hardware
from app import resolve
from app import runtime
from app import schemas
from app.api import deps

router = fastapi.APIRouter(tags=["catalog"])


@router.get("/catalog")
def get_catalog(rt: deps.Runtime) -> schemas.CatalogOut:
    """Lists every model Bloom can download, and which variants it has.

    Each variant says whether it fits this machine, ignoring what is loaded.
    """
    facts = rt.facts()
    return schemas.CatalogOut(
        models=[
            schemas.ModelOut(
                **model.model_dump(exclude={"variants"}),
                variants=[
                    _variant(rt, facts, model, variant)
                    for variant in model.variants
                ],
            )
            for model in rt.catalog.models.values()
        ],
        roles=rt.catalog.roles,
    )


def _variant(
    rt: runtime.Runtime,
    facts: resolve.Facts,
    model: catalog.Model,
    variant: catalog.Variant,
) -> schemas.VariantOut:
    missing = rt.store.missing_bytes(variant)
    return schemas.VariantOut(
        **variant.model_dump(),
        downloaded=missing == 0,
        missing_bytes=missing,
        fit=resolve.fit(facts, model, variant),
    )


@router.get("/hardware")
def get_hardware(rt: deps.Runtime) -> hardware.Hardware:
    """Describes this machine, what is free on it now and Bloom's budgets."""
    return rt.hardware.now(rt.usage)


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
            missing[file.sha256] = rt.store.file_missing_bytes(file)
    return schemas.PlanOut(
        slots=slots,
        download_bytes=sum(missing.values()),
        satisfied=all(slot.status == "ok" for slot in slots if slot.required),
    )
