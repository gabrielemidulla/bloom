"""Resolution: which variant a role runs, and where, on this machine.

For a slot the order is:

1. an admin's binding of the role, used as is (a provider's model only if
   the slot is not `local_only`);
2. the role's existing binding, if it still satisfies capability + features
   and is a catalog variant;
3. the first tier that fits this machine, with the best-quality variant of
   its model that fits the largest suitable device (a slot without tiers uses
   the system default role of its capability);
4. otherwise unsatisfied, with the reason of the closest miss.

A provider's model answers outside this machine, so only an admin's binding
of that very role uses one: resolution never picks one, and a slot never
shares a default role bound to one.

Everything here is pure: the caller passes the facts in.
"""

from collections.abc import Callable
import dataclasses
from typing import Literal

import pydantic

from app import catalog
from app import hardware
from app import ledger
from app import providers
from app import state
from app import store


class SlotIn(pydantic.BaseModel):
    """A model slot to resolve, as declared by a module or a system role.

    Attributes:
        role: Role name, e.g. `voice-notes.summarizer` or `chat.default`.
        capability: What the slot needs.
        features: Abilities the model must have.
        required: Whether the module cannot run without it.
        local_only: Whether its data must stay on this machine, so that it
            is never served by a provider's model.
        tiers: Machine classes and models, best first; when empty the slot
            uses the system default role of its capability.
    """

    model_config = pydantic.ConfigDict(extra="forbid")

    role: catalog.RoleName
    capability: catalog.Capability
    features: list[str] = []
    required: bool = True
    local_only: bool = False
    tiers: list[catalog.Tier] = []


class SlotPlan(pydantic.BaseModel):
    """How one slot resolves.

    Attributes:
        role: The slot's role.
        status: `ok`, or `unsatisfied` when nothing fits.
        source: `admin`, `binding`, `tier` or `default` (the system default
            role, which the slot then shares).
        model: Catalog model id.
        variant: Catalog variant id, or `<provider>:<model>`.
        remote: The provider's model, when one answers: what is sent
            leaves this machine.
        device: Device it would load on, e.g. `cuda:0` or `cpu`.
        engine: Engine that runs it; none for a provider's model.
        downloaded: Whether every file is already in the store.
        download_bytes: Bytes still to fetch; parts already on disk do not
            count.
        memory_mb: Expected memory use on `device`.
        context: The context window it runs with, in tokens, where known:
            how much a request may hold, its answer included.
        license: License of the model.
        dimensions: Embedding size, for embed slots.
        required: Copied from the slot.
        reason: A sentence for people: why this choice, or why none.
    """

    role: str
    status: Literal["ok", "unsatisfied"]
    source: Literal["admin", "binding", "tier", "default"] | None = None
    model: str | None = None
    variant: str | None = None
    remote: providers.Remote | None = None
    device: str | None = None
    engine: str | None = None
    downloaded: bool = False
    download_bytes: int = 0
    memory_mb: int | None = None
    context: int | None = None
    license: catalog.License | None = None
    dimensions: int | None = None
    required: bool = True
    reason: str


@dataclasses.dataclass(frozen=True)
class Facts:
    """What resolution needs to know about the world.

    Attributes:
        catalog: The catalog.
        hardware: This machine.
        bindings: Current role bindings.
        context: Context size chat models run with (before model caps).
        embed_context: Context size embedding models run with.
        need: Memory a variant needs on a device kind at a context size.
        store: The blob store, for download state.
        remote: Providers' models by variant id.
        ram_cap_mb: The admin's cap on the RAM Bloom may use, if any.
    """

    catalog: catalog.Catalog
    hardware: hardware.Hardware
    bindings: dict[str, state.Binding]
    context: int
    embed_context: int
    need: Callable[[catalog.Variant, str, int], ledger.Need]
    store: store.BlobStore
    remote: dict[str, providers.Remote] = dataclasses.field(
        default_factory=dict
    )
    ram_cap_mb: int | None = None


def context_for(
    facts: Facts, model: catalog.Model, variant: catalog.Variant
) -> int:
    """Returns the context a variant runs with.

    Its own fixed window, else Bloom's setting, capped at its model's
    maximum.
    """
    if variant.context is not None:
        return variant.context
    if model.context_max is None:
        return 0
    if model.capability == catalog.Capability.EMBED:
        return min(facts.embed_context, model.context_max)
    return min(facts.context, model.context_max)


def placements(
    facts: Facts,
    model: catalog.Model,
    variant: catalog.Variant,
    kind: catalog.DeviceKind | None = None,
) -> list[ledger.Placement]:
    """Lists the devices a variant could load on, preferred first.

    Devices of a preferred kind come first and, within a kind, the largest
    budget first. Only devices whose budget can hold at least the least the
    variant runs in are listed, and a GPU only if the machine's RAM can
    hold what the variant keeps there besides (`_ram_short`).

    Args:
        facts: The world.
        model: The variant's model.
        variant: The variant.
        kind: Restrict to this device kind.

    Returns:
        Placements with the memory need on each device.
    """
    context = context_for(facts, model, variant)
    candidates = []
    for device in facts.hardware.devices:
        if device.kind not in variant.devices or (kind and device.kind != kind):
            continue
        need = facts.need(variant, device.kind, context)
        if need.min_mb <= device.budget_mb and not _ram_short(
            facts, device, need
        ):
            candidates.append((device, need))
    candidates.sort(
        key=lambda item: (
            variant.devices.index(catalog.DeviceKind(item[0].kind)),
            -item[0].budget_mb,
        )
    )
    return [ledger.Placement(device.id, need) for device, need in candidates]


class Fit(pydantic.BaseModel):
    """How a variant fits this machine when nothing else is loaded.

    Attributes:
        kind: `gpu`, `cpu`, or `none` when it fits no device.
        device: Device it would load on, e.g. `cuda:0`.
        memory_mb: Memory it is expected to need there (on the closest
            device when it fits none).
        reason: A sentence for people.
    """

    kind: Literal["gpu", "cpu", "none"]
    device: str | None
    memory_mb: int | None
    reason: str


def fit(facts: Facts, model: catalog.Model, variant: catalog.Variant) -> Fit:
    """Says where a variant would load on an empty machine, or why nowhere.

    Uses the same needs and device budgets as resolution and the
    scheduler, but ignores what is loaded now.
    """
    hw = facts.hardware
    fits = placements(facts, model, variant)
    if fits:
        device = next(d for d in hw.devices if d.id == fits[0].device)
        want = fits[0].need.want_mb
        need = _round_gb(want / 1024)
        if device.kind == catalog.DeviceKind.CPU:
            return Fit(
                kind="cpu",
                device=device.id,
                memory_mb=want,
                reason=f"Runs on CPU; needs {need} GB of RAM.",
            )
        total = _round_gb(device.total_mb / 1024)
        return Fit(
            kind="gpu",
            device=device.id,
            memory_mb=want,
            reason=(
                f"Fits on {_gpu_name(hw, device)} ({need} GB of {total} GB)."
                if want <= device.budget_mb
                else f"Runs on {_gpu_name(hw, device)} in less than the "
                f"{need} GB it wants for full speed, more slowly."
            ),
        )
    usable = sorted(
        (d for d in hw.devices if d.kind in variant.devices),
        key=lambda d: (variant.devices.index(d.kind), -d.budget_mb),
    )
    if not usable:
        names = {"cuda": "an NVIDIA GPU", "metal": "Apple Metal"}
        wanted = " or ".join(names.get(kind, kind) for kind in variant.devices)
        return Fit(
            kind="none",
            device=None,
            memory_mb=None,
            reason=f"Needs {wanted}; this machine has none.",
        )
    closest = usable[0]
    found = facts.need(
        variant, closest.kind, context_for(facts, model, variant)
    )
    ram = _ram_short(facts, closest, found)
    if ram and found.min_mb <= closest.budget_mb:
        total = _round_gb(facts.hardware.ram_total_mb / 1024)
        need, may = _amounts(ram, _ram_room(facts))
        return Fit(
            kind="none",
            device=None,
            memory_mb=found.min_mb,
            reason=f"Needs {need} of RAM beside the GPU to keep its weights "
            f"at hand; Bloom may use {may} of this machine's {total} GB.",
        )
    need_mb = found.min_mb
    memory = "RAM" if closest.kind == catalog.DeviceKind.CPU else "VRAM"
    total = _round_gb(closest.total_mb / 1024)
    if need_mb > closest.total_mb:
        need = _round_gb(need_mb / 1024)
        reason = (
            f"Needs {need} GB of {memory}{window(variant)}; this machine has "
            f"{total} GB."
        )
    else:
        need, may = _amounts(need_mb, closest.budget_mb)
        reason = (
            f"Needs {need} of {memory}{window(variant)}; Bloom may use "
            f"{may} of this machine's {total} GB."
        )
    return Fit(kind="none", device=None, memory_mb=need_mb, reason=reason)


def window(variant: catalog.Variant) -> str:
    """Names a variant's fixed context window, which never shrinks to fit.

    Returns:
        A clause to follow what it needs, or "" without a fixed window.
    """
    if variant.context is None:
        return ""
    return f" with its fixed {variant.context:,}-token context window"


def instead(
    facts: Facts, model: catalog.Model, variant: catalog.Variant
) -> str:
    """Names what to bind in place of a variant that cannot load.

    Returns:
        The largest smaller fixed window of the same model that fits this
        machine, if any, else "a smaller model".
    """
    smaller = [
        other
        for other in model.variants
        if other.context
        and variant.context
        and other.context < variant.context
        and placements(facts, model, other)
    ]
    if not smaller:
        return "a smaller model"
    best = max(smaller, key=lambda other: other.context or 0)
    return f"its {best.context:,}-token variant ({best.id}) or a smaller model"


def _ram_short(facts: Facts, device: hardware.Device, need: ledger.Need) -> int:
    """Returns the RAM a GPU placement keeps beside it, if more than fits.

    It keeps the most granted the least, but the grant a device can give
    it is what counts. It is compared with the RAM models may use
    (`_ram_room`), not the machine's total: the system, Bloom's own
    services and a browser hold several GB of it, and a variant that only
    fits the total would be refused after its download.

    Returns:
        The RAM it needs, or 0 when the machine's RAM can hold it.
    """
    if device.kind == catalog.DeviceKind.CPU:
        return 0
    grant = min(need.want_mb, device.budget_mb)
    ram = ledger.needs(ledger.Placement(device.id, need), grant).get("cpu", 0)
    return ram if ram > _ram_room(facts) else 0


def _ram_room(facts: Facts) -> int:
    """Returns the RAM models may use: three quarters, less a reserve.

    A fixed share of the machine, as a GPU is sized as if empty
    (`hardware.detect`): what happened to be running when the manager
    started must not decide for good what fits, as every request resolves
    its placements again. Only the scheduler reads what is free now.
    """
    room = facts.hardware.ram_total_mb * 3 // 4 - hardware.RAM_RESERVE_MB
    if facts.ram_cap_mb is not None:
        room = min(room, facts.ram_cap_mb)
    return room


def _gpu_name(hw: hardware.Hardware, device: hardware.Device) -> str:
    for gpu in hw.gpus:
        if f"cuda:{gpu.index}" == device.id:
            return f"the {gpu.name}"
    if device.kind == catalog.DeviceKind.METAL:
        return "the Apple GPU"
    return device.id


def resolve(facts: Facts, slot: SlotIn) -> SlotPlan:
    """Resolves one slot; see the module docstring for the order."""
    binding = facts.bindings.get(slot.role)
    if binding is not None and binding.remote and slot.local_only:
        binding = None
    if binding is not None and binding.origin == "admin":
        return _from_binding(facts, slot, binding, "admin")
    if binding is not None and _satisfies(facts, binding, slot):
        return _from_binding(facts, slot, binding, "binding")
    if not slot.tiers:
        return _from_default(facts, slot)
    return _from_tiers(facts, slot, slot.tiers, "tier")


def _from_default(facts: Facts, slot: SlotIn) -> SlotPlan:
    default_role = f"{slot.capability}.default"
    if slot.role != default_role:
        binding = facts.bindings.get(default_role)
        if binding is not None and _satisfies(facts, binding, slot):
            plan = _from_binding(facts, slot, binding, "default")
            plan.reason = f"Shares {default_role}. {plan.reason}"
            return plan
    default = facts.catalog.roles.get(default_role)
    if default is None:
        return _unsatisfied(
            slot, f"No tiers given and no default for {slot.capability}."
        )
    source = "tier" if slot.role == default_role else "default"
    return _from_tiers(facts, slot, default.tiers, source)


def _from_tiers(
    facts: Facts,
    slot: SlotIn,
    tiers: list[catalog.Tier],
    source: Literal["tier", "default"],
) -> SlotPlan:
    reason = "No tier fits this machine."
    for tier in tiers:
        model = facts.catalog.models.get(tier.model)
        if model is None:
            reason = f"{tier.model!r} is not in the catalog."
            continue
        missing = _missing(model, slot)
        if missing:
            reason = missing
            continue
        shortfall = _machine_shortfall(facts.hardware, tier)
        if shortfall:
            reason = shortfall
            continue
        found = _best_fit(facts, model, tier.device)
        if found:
            variant, placement = found
            why = _fits(facts, placement)
            return _plan(facts, slot, model, variant, placement, source, why)
        reason = _too_big(facts, model, tier.device)
    return _unsatisfied(slot, reason)


def _best_fit(
    facts: Facts, model: catalog.Model, kind: catalog.DeviceKind | None
) -> tuple[catalog.Variant, ledger.Placement] | None:
    """Picks the best-quality variant that fits the preferred device.

    A tier's device kind is the only one it may use. Without one, the
    preferred kind is the first the model's best variant prefers that this
    machine has (a GPU, usually), and only when no variant fits a device of
    that kind do other kinds count. A variant that gets all it wants there
    beats a better one that would run in less.
    """
    variants = sorted(model.variants, key=lambda v: -v.quality)
    restricts: tuple[catalog.DeviceKind | None, ...] = (kind,)
    if kind is None:
        present = {device.kind for device in facts.hardware.devices}
        preferred = next((k for k in variants[0].devices if k in present), None)
        restricts = (preferred, None)
    for restrict in restricts:
        found = [
            (variant, fits[0])
            for variant in variants
            if (fits := placements(facts, model, variant, restrict))
        ]
        whole = [
            (variant, placement)
            for variant, placement in found
            if placement.need.want_mb <= _budget(facts, placement)
        ]
        if found:
            return (whole or found)[0]
    return None


def _budget(facts: Facts, placement: ledger.Placement) -> int:
    return next(
        device.budget_mb
        for device in facts.hardware.devices
        if device.id == placement.device
    )


def _fits(facts: Facts, placement: ledger.Placement) -> str:
    budget = _budget(facts, placement)
    need = _round_gb(placement.need.want_mb / 1024)
    have = _round_gb(budget / 1024)
    if placement.need.want_mb > budget:
        return (
            f"Runs on {placement.device} in the {have} GB Bloom may use "
            f"there, less than the {need} GB it wants, so more slowly."
        )
    return (
        f"Fits {placement.device}: needs {need} GB of the {have} GB "
        "Bloom may use there."
    )


def _from_binding(
    facts: Facts,
    slot: SlotIn,
    binding: state.Binding,
    source: Literal["admin", "binding", "default"],
) -> SlotPlan:
    why = "Chosen by an admin." if source == "admin" else "Already bound."
    # A module's slot is known only here, not when its role was bound.
    if binding.capability != slot.capability:
        return _unsatisfied(
            slot,
            f"Bound to {binding.variant!r}, a {binding.capability} model; "
            f"this role needs a {slot.capability} model. Bind it again.",
        )
    if binding.remote:
        remote = facts.remote.get(binding.variant)
        if remote is None:
            return _unsatisfied(
                slot,
                f"Bound to {binding.variant!r}, which its provider no longer "
                "offers. Bind the role again.",
            )
        return SlotPlan(
            role=slot.role,
            status="ok",
            source=source,
            variant=binding.variant,
            remote=remote,
            context=remote.context,
            downloaded=True,
            required=slot.required,
            reason=f"{why} Answered by {remote.provider_name} "
            f"({remote.host}): what it is sent leaves this machine.",
        )
    found = facts.catalog.variant(binding.variant)
    if found is None:
        return _unsatisfied(
            slot,
            f"Bound to {binding.variant!r}, which is no longer in the catalog.",
        )
    model, variant = found
    fits = placements(facts, model, variant)
    if fits:
        why = f"{why} {_fits(facts, fits[0])}"
    else:
        plan = _plan(facts, slot, model, variant, None, source, why)
        plan.reason = f"{why} {_too_big(facts, model, None, variant)}"
        return plan
    return _plan(facts, slot, model, variant, fits[0], source, why)


def _plan(
    facts: Facts,
    slot: SlotIn,
    model: catalog.Model,
    variant: catalog.Variant,
    placement: ledger.Placement | None,
    source: Literal["admin", "binding", "tier", "default"],
    why: str,
) -> SlotPlan:
    missing = facts.store.missing_bytes(variant)
    return SlotPlan(
        role=slot.role,
        status="ok",
        source=source,
        model=model.id,
        variant=variant.id,
        device=placement.device if placement else None,
        engine=variant.engine,
        downloaded=missing == 0,
        download_bytes=missing,
        memory_mb=placement.need.want_mb if placement else None,
        context=context_for(facts, model, variant) or None,
        license=model.license,
        dimensions=model.dimensions,
        required=slot.required,
        reason=why,
    )


def _unsatisfied(slot: SlotIn, reason: str) -> SlotPlan:
    return SlotPlan(
        role=slot.role,
        status="unsatisfied",
        required=slot.required,
        reason=reason,
    )


def _satisfies(facts: Facts, binding: state.Binding, slot: SlotIn) -> bool:
    if binding.capability != slot.capability or binding.remote:
        return False
    found = facts.catalog.variant(binding.variant)
    return found is not None and not _missing(found[0], slot)


def _missing(model: catalog.Model, slot: SlotIn) -> str | None:
    """Says why a model cannot serve the slot, or None if it can."""
    if model.capability != slot.capability:
        return (
            f"{model.name} is a {model.capability} model, not "
            f"{slot.capability}."
        )
    absent = [f for f in slot.features if f not in model.features]
    if absent:
        return f"{model.name} lacks {', '.join(absent)}."
    return None


def _machine_shortfall(hw: hardware.Hardware, tier: catalog.Tier) -> str | None:
    """Says how this machine misses a tier's minimums; None if it meets them."""
    if tier.min_vram_gb is not None:
        have = hw.largest_gpu_mb() / 1024
        if have < tier.min_vram_gb:
            return (
                f"Needs {tier.min_vram_gb:g} GB VRAM; this machine has "
                f"{_round_gb(have)} GB."
            )
    if tier.min_ram_gb is not None:
        have = hw.ram_total_mb / 1024
        if have < tier.min_ram_gb:
            return (
                f"Needs {tier.min_ram_gb:g} GB RAM; this machine has "
                f"{_round_gb(have)} GB."
            )
    if tier.device is not None and not any(
        device.kind == tier.device for device in hw.devices
    ):
        return f"Needs a {tier.device} device; this machine has none."
    return None


def _too_big(
    facts: Facts,
    model: catalog.Model,
    kind: catalog.DeviceKind | None,
    variant: catalog.Variant | None = None,
) -> str:
    """Says how far the device closest to holding a model falls short."""
    variants = [variant] if variant else model.variants
    shortfalls = [
        (facts.need(v, device.kind, context_for(facts, model, v)), device, v)
        for device in facts.hardware.devices
        if kind is None or device.kind == kind
        for v in variants
        if device.kind in v.devices
    ]
    if not shortfalls:
        return f"No device of this machine can run {model.name}."
    need, device, closest = min(
        shortfalls, key=lambda s: s[0].min_mb - s[1].budget_mb
    )
    ram = _ram_short(facts, device, need)
    if ram and need.min_mb <= device.budget_mb:
        total = _round_gb(facts.hardware.ram_total_mb / 1024)
        least, may = _amounts(ram, _ram_room(facts))
        return (
            f"{model.name} needs {least} of RAM beside the GPU to keep its "
            f"weights at hand; Bloom may use {may} of this machine's {total} "
            "GB."
        )
    least, free = _amounts(need.min_mb, device.budget_mb)
    if device.kind == catalog.DeviceKind.CPU:
        return (
            f"{model.name} needs {least} of RAM; models may use {free} of it."
        )
    return (
        f"{model.name} needs {least} on "
        f"{_gpu_name(facts.hardware, device)}{window(closest)}, which has "
        f"{free} free for models."
    )


def _round_gb(gb: float) -> str:
    return f"{gb:.1f}".removesuffix(".0")


def _amounts(need_mb: int, room_mb: int) -> tuple[str, str]:
    """Says what is needed and what there is, in MiB if GB reads the same."""
    need, room = _round_gb(need_mb / 1024), _round_gb(room_mb / 1024)
    if need == room:
        return f"{need_mb:,} MiB", f"{room_mb:,} MiB"
    return f"{need} GB", f"{room} GB"
