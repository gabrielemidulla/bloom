"""Decides, without side effects, how to serve a request for a model.

- `plan()` walks a ladder on every placement of the fastest kind of device:
  reuse the loaded instance; grant its want out of free memory; evict idle
  instances that are cold (unused for `warm_for`), least recently used
  first; grant less than its want, if at least its least, next to warm,
  busy and pinned instances; evict warm idle ones, granted no more than
  leaves them room to come back at their least where that fits, so that
  two models asked in turn share a device rather than evict each other at
  every turn. It takes the highest
  rung any device of that kind offers, the first device on a tie: a free
  second GPU before shrinking on the first. Where none fits, it waits for
  busy or loading instances rather than use a slower kind (the CPU),
  unless no device of the faster kind can ever hold even its least next
  to pinned instances and other programs: a model on the CPU runs many
  times slower than a short wait for the GPU. Past the last kind it
  refuses, saying why.
- What was given up is said in notes: less memory than it wants and what
  it shares the device with, as things are when asked; or the CPU, and
  why, as things were when it loaded. While it loads, a note also says
  why it loads again: a restart (`restarted`) or, said by the scheduler,
  an earlier eviction (`reloaded`).
- An idle instance granted less than its want is restarted at its next
  request once it could get 15 % more of what is free, without unloading
  any other instance: a restart to grow never undoes a share, which the
  neighbour's next request would undo in turn. One put on a slower kind of
  device for want of memory, once a faster one could hold it again. A
  restart is planned and run with the instance's own spec; if the larger
  grant fails to start, it starts again in the grant it had.
- A request that needs more than an instance holds (an image model sent
  more reference pictures) has the RAM it needs beyond it reserved in
  place, where its grant is enough and the RAM free: RAM is no budget its
  engine is told. Otherwise the instance restarts with the request's
  spec, planned as a load with the instance counted as gone: unlike
  growing for speed, the request cannot run without that memory, so idle
  neighbours are unloaded by the same rules as for a first load. It is
  refused only where it could never fit, before it waits for anything.
- A request that merges LoRAs into the weights (`LoadSpec.merged`) runs
  only on an instance that merged the same LoRAs at the same strengths,
  or none yet (it takes the first in place, where there is room), and
  restarts any other as such a need: its engine would keep each set it
  merged in memory until it stops. A request that merges none runs on
  any.
"""

from collections.abc import Callable, Iterable, Mapping, Sequence
import dataclasses
import enum
import itertools

from app import hardware
from app import ledger

# Less than this used by other programs is a desktop's own use of a GPU:
# not worth naming as the reason a model does not fit.
_NOTABLE_MB = 512
# A restart costs a load; an instance granted less than it wants is
# restarted only for at least this much more. That margin also keeps
# capacity that wavers around a grant from restarting it back and forth.
_REGROW = 1.15
# What a GPU driver holds for each process but does not attribute to it,
# so readings count it as other programs': 12 MiB per engine, measured on
# an RTX 3060. Room left for a neighbour to come back is sized from a
# reading without the loading engine's. The margin is small on purpose:
# the default pair, Qwen4 and klein q8 at their least, leaves that card
# only 22 MiB beyond the 12.
_UNLISTED_MB = 16
_HELD_BY = {
    "others": "other programs use {}",
    "stray": "a model Bloom could not stop holds {}",
    "pinned": "pinned models hold {}",
}


class Step(enum.StrEnum):
    """The rungs of the ladder `plan()` walks, top first."""

    REUSE = "reuse"
    RESTART = "restart"
    FREE = "free"
    EVICT = "evict"
    SHRINK = "shrink"
    EVICT_WARM = "evict_warm"
    WAIT = "wait"
    SLOWER = "slower"
    REFUSE = "refuse"


# The rungs that load, highest first: a request takes the highest any
# device of the fastest kind that can hold it offers.
_RUNGS = (Step.FREE, Step.EVICT, Step.SHRINK, Step.EVICT_WARM)


@dataclasses.dataclass(frozen=True)
class Plan:
    """What to do for one request, decided without side effects.

    Attributes:
        step: The rung taken. `RESTART` loads the instance anew, with the
            old one among the victims; `WAIT` waits for busy or loading
            instances; `SLOWER` is a rung on a slower kind of device.
        placement: Where it runs, for a load or `REUSE`.
        grant_mb: Device memory granted.
        victims: Idle instances to stop first.
        notes: What the instance gives up to run, besides memory on its
            device (`shared()` says that as things stand); for `RESTART`,
            why it restarts; for a `REUSE` on the CPU, why this request
            cannot run on a faster device, in place of its load's.
        reason: Why: for the log (`RESTART`), for people (`REFUSE`).
        causes: `REFUSE` only, what stands in the way besides the devices'
            size: `pinned` instances, `others` (other programs), a `stray`
            (an engine Bloom could not stop), an `unreadable` device.
        spec: `RESTART`, and a `REUSE` that holds more in place: what the
            instance runs as from now (`placement` is one of its own).
        fallback: A restart in place: the instance it replaces, to start
            again as it was if the restart fails.
        room_for: Victims it is granted less to leave room for, to come
            back beside it (`EVICT_WARM`, `_beside`); for a restart for
            other merged LoRAs, and a `REUSE` that holds more in place,
            those the instance still leaves room for.
    """

    step: Step
    placement: ledger.Placement | None = None
    grant_mb: int = 0
    victims: tuple[ledger.Instance, ...] = ()
    notes: tuple[ledger.Note, ...] = ()
    reason: str = ""
    causes: frozenset[str] = frozenset()
    spec: ledger.LoadSpec | None = None
    fallback: ledger.Instance | None = None
    room_for: tuple[ledger.Instance, ...] = ()


def plan(
    spec: ledger.LoadSpec,
    instances: Sequence[ledger.Instance],
    readings: Mapping[str, ledger.Reading | None],
    now: float,
    *,
    warm_for: float,
    names: Mapping[str, str] | None = None,
) -> Plan:
    """Decides how to serve a request for `spec`; changes no state.

    Args:
        spec: What the request needs.
        instances: Every instance in the ledger. One with `spec.key`, if
            any, is ready: the caller waits out any other state first.
        readings: Each device's reading, None where it cannot be read. Only
            the devices the decision needs are looked up, so a mapping that
            reads a device on first lookup (as the scheduler's does, from
            the driver and `/proc`) reads no more than that.
        now: Clock time.
        warm_for: Seconds an idle instance counts as in use after its last
            request: next to it, others are granted less instead.
        names: What people call each device (`hardware.called`), for
            the reasons and notes it gives.

    Returns:
        The plan.
    """
    called = _namer(names)
    existing = next((i for i in instances if i.key == spec.key), None)
    if existing is None:
        return _load(spec, instances, readings, now, warm_for, called)
    if spec.plain is not None and not existing.pinned:
        # A pinned model is never moved: it answers as it stands.
        moved = _to_plain(
            spec, existing, instances, readings, now, warm_for, called
        )
        if moved is not None:
            return moved
    asked = next(
        (p for p in spec.placements if p.device == existing.placement.device),
        None,
    )
    # An engine started for other merged LoRAs would keep another merged
    # copy of the weights beside theirs, which nothing reserved.
    remerge = bool(spec.merged) and spec.merged != existing.spec.merged
    if not remerge and (asked is None or not _short(spec, asked, existing)):
        return _keep_or_restart(
            spec, existing, instances, readings, now, warm_for, called
        )
    return _grow(
        spec,
        asked,
        existing,
        instances,
        readings,
        now,
        warm_for,
        called,
        remerge=remerge,
    )


def _load(
    spec: ledger.LoadSpec,
    instances: Sequence[ledger.Instance],
    readings: Mapping[str, ledger.Reading | None],
    now: float,
    warm_for: float,
    called: Callable[[str], str],
    gone: ledger.Instance | None = None,
) -> Plan:
    """Plans a load of `spec` (`plan()`), with `gone` counted as stopped."""
    if spec.plain is not None:
        spec = _as_plain(spec, instances, readings, gone)
    reasons = []
    causes = set()
    wait = False
    for group in _by_kind(spec.placements):
        found = []
        for placement in group:
            devices = ledger.needs(placement, placement.need.min_mb)
            unknown = [d for d in devices if readings[d] is None]
            if unknown:
                reasons.append(
                    f"Bloom cannot read {called(unknown[0])} (the driver did "
                    "not answer)"
                )
                causes.add("unreadable")
                continue
            rung = _ladder(
                placement, instances, readings, now, warm_for, gone=gone
            )
            if rung is not None:
                found.append(rung)
                continue
            shortfalls = _never_fits(placement, instances, readings, gone)
            if shortfalls:
                reasons.append(_refusal(shortfalls, called))
                causes.update(c for s in shortfalls for c in s.held_mb)
            else:
                wait = True
        if found:
            best = min(found, key=_rung)
            if group[0] is spec.placements[0]:
                return best
            notes = best.notes
            if best.placement.device == "cpu":
                why = "; ".join(reasons)
                note = ledger.Note("cpu", f"Runs on the CPU, slowly: {why}.")
                notes = (*notes, note)
            return dataclasses.replace(best, step=Step.SLOWER, notes=notes)
        if wait:
            # Busy or loading instances will make room on this faster kind.
            return Plan(Step.WAIT)
    return Plan(
        Step.REFUSE, reason="; ".join(reasons), causes=frozenset(causes)
    )


def _as_plain(
    spec: ledger.LoadSpec,
    instances: Sequence[ledger.Instance],
    readings: Mapping[str, ledger.Reading | None],
    gone: ledger.Instance | None,
) -> ledger.LoadSpec:
    """Leaves out kinds of device slower than `spec.plain` could run on.

    A request that needs more than its model's own least runs where the
    model would run without it, whether or not it is loaded: where that
    could never hold the request, it is refused at once, saying how much
    less would fit, rather than run minutes a picture on the CPU. Only the
    devices `spec` may still use count: not one its engine failed on.
    """
    devices = {p.device for p in spec.placements}
    groups = _by_kind([p for p in spec.plain.placements if p.device in devices])
    for index, group in enumerate(groups):
        if any(
            all(readings[d] is not None for d in ledger.needs(p, p.need.min_mb))
            and not _never_fits(p, instances, readings, gone)
            for p in group
        ):
            kinds = {hardware.kind(g[0].device) for g in groups[: index + 1]}
            return dataclasses.replace(
                spec,
                placements=tuple(
                    p
                    for p in spec.placements
                    if hardware.kind(p.device) in kinds
                ),
            )
    return spec


def awaited(
    instance: ledger.Instance,
    instances: Iterable[ledger.Instance],
    now: float,
    warm_for: float,
) -> tuple[ledger.Instance, ...]:
    """Returns the models `instance` left room for that may come back yet.

    Those its load unloaded and left room for (`Instance.room_for`), while
    they are warm and not loaded again, anywhere: then the room is theirs.

    Args:
        instance: The instance.
        instances: Every instance in the ledger.
        now: Clock time.
        warm_for: Seconds an idle instance stays warm.
    """
    loaded = {i.key for i in instances if i not in instance.room_for}
    return tuple(
        i
        for i in instance.room_for
        if now - i.last_used < warm_for and i.key not in loaded
    )


def _to_plain(
    spec: ledger.LoadSpec,
    existing: ledger.Instance,
    instances: Sequence[ledger.Instance],
    readings: Mapping[str, ledger.Reading | None],
    now: float,
    warm_for: float,
    called: Callable[[str], str],
) -> Plan | None:
    """Plans `spec` as a load where `existing` is slower than `_as_plain`.

    Loaded or not, a request that needs more than its model's own least
    runs on no slower kind of device than the model would without it: one
    loaded on the CPU, when the GPU was full, answers as a first load
    would now, so it is refused or restarted on the GPU.

    Returns:
        The plan, or None where `existing` runs on a kind the request may
        use.
    """
    tried = {p.device for p in existing.spec.placements}
    spec = dataclasses.replace(
        spec, placements=tuple(p for p in spec.placements if p.device in tried)
    )
    kinds = {
        hardware.kind(p.device)
        for p in _as_plain(spec, instances, readings, existing).placements
    }
    if not kinds or hardware.kind(existing.placement.device) in kinds:
        return None
    found = _load(spec, instances, readings, now, warm_for, called, existing)
    if found.step is Step.REFUSE:
        return found
    if existing.busy or found.step is Step.WAIT:
        return Plan(Step.WAIT)
    device = found.placement.device
    # A move, not a grow: an engine that fails there lands on the next
    # device, as a first load's would, and stays (`failed_on`).
    return _restart(
        found,
        existing,
        spec,
        f"{device} can hold it",
        f"Restarting on {called(device)}, which has room for it again, so "
        "that it runs faster.",
    )


def failed_on(device: str) -> ledger.Note:
    """Says that an instance runs on the CPU because it failed on `device`.

    Args:
        device: What people call the device (`hardware.called`).
    """
    return ledger.Note(
        "cpu",
        f"Runs on the CPU, slowly: it failed on {device}. "
        "Unload it to try the GPU again.",
    )


def reloaded(by: str | None) -> ledger.Note:
    """Says that an instance loads again because it was unloaded for `by`.

    Args:
        by: The name of the model it was unloaded for; None for other
            programs.
    """
    return ledger.Note(
        "reloaded",
        f"Loading again, because {by or 'other programs'} needed the memory "
        "it was using.",
    )


def shared(
    instance: ledger.Instance,
    device: str,
    neighbours: Sequence[str],
    reading: ledger.Reading | None,
    cap_mb: int | None,
    room_for: Sequence[str] = (),
) -> ledger.Note:
    """Says what an instance granted less than its want shares its device with.

    Args:
        instance: The instance.
        device: What people call its device (`hardware.called`).
        neighbours: The names of the other models on its device.
        reading: Its device's reading now, None if it cannot be read.
        cap_mb: An admin's cap on its device.
        room_for: The names of the models its load unloaded and left room
            for (`Plan.room_for`).

    Returns:
        Other models, other programs, an admin's cap; with none of those,
        the models it left room for; or, if nothing is there any more,
        that it was all the device had when it loaded.
    """
    need = instance.placement.need
    sharing = list(neighbours)
    if reading is not None and reading.others_mb >= _NOTABLE_MB:
        sharing.append("other programs")
    if reading is not None and reading.stray_mb >= _NOTABLE_MB:
        sharing.append("a model Bloom could not stop")
    why = [f"next to {' and '.join(sharing)}"] if sharing else []
    if reading is not None and reading.capped:
        why.append(f"within the {_gb(cap_mb)} an admin allows models there")
    if not why and room_for:
        why.append(f"leaving room for {' and '.join(room_for)} to come back")
    if not why:
        why.append(f"which was all {device} had for it when it loaded")
    return ledger.Note(
        "shared",
        f"Runs in {_gb(instance.reserved_mb)} of the {_gb(need.want_mb)} "
        f"it wants on {device}, {', '.join(why)}, so it is slower.",
    )


def pick_victims(
    needs: dict[str, int],
    free: Callable[[Sequence[ledger.Instance]], dict[str, int]],
    candidates: Sequence[ledger.Instance],
) -> list[ledger.Instance] | None:
    """Picks instances to evict, in order, until `needs` fit.

    Args:
        needs: MiB to find free, per device.
        free: Returns the MiB free per device once the given instances
            have gone; at least the devices of `needs`.
        candidates: Instances that may go, in the order they would.

    Returns:
        The instances to evict (possibly none), or None if evicting every
        candidate does not make room.
    """
    victims = []
    room = free(victims)
    if all(needs[d] <= room[d] for d in needs):
        return victims
    for instance in candidates:
        if not any(
            needs[d] > room[d] and ledger.held(instance, d) for d in needs
        ):
            continue
        victims.append(instance)
        room = free(victims)
        if all(needs[d] <= room[d] for d in needs):
            return victims
    return None


def _by_kind(
    placements: Sequence[ledger.Placement],
) -> list[list[ledger.Placement]]:
    """Groups placements by their device's kind, keeping their order."""
    return [
        list(group)
        for _, group in itertools.groupby(
            placements, key=lambda p: hardware.kind(p.device)
        )
    ]


def _rung(found: Plan) -> int:
    """Ranks a rung: the higher up the ladder, the smaller."""
    return _RUNGS.index(found.step)


def _keep_or_restart(
    spec: ledger.LoadSpec,
    existing: ledger.Instance,
    instances: Sequence[ledger.Instance],
    readings: Mapping[str, ledger.Reading | None],
    now: float,
    warm_for: float,
    called: Callable[[str], str],
) -> Plan:
    """Reuses a ready instance, unless it should restart elsewhere or larger.

    Only an idle, unpinned one is restarted, and only when that needs no
    wait: on a faster kind of device that can hold this request (`spec`),
    as a new load of it would be (another device of its own kind is no
    faster), so that one loaded on the CPU for a larger request comes back
    with the next that fits; or where it is, with its own spec, when that
    grants it at least `_REGROW` times as much without unloading any other
    instance, if its need `regrows`. Kept on the CPU where a faster device
    could never hold this request, it says why for this request: the one
    it loaded for may have needed more.

    A restart to grow never undoes a share: a neighbour it unloaded, cold
    or warm, would at its next request leave it less again (`_beside`),
    three loads to end where it started. Nor does it grow while a model
    it left room for is `awaited`: that room is free only until the model
    comes back. It grows into memory that other programs, or a neighbour
    whose keep-alive ended, gave back.
    """
    keep = Plan(Step.REUSE, existing.placement, existing.reserved_mb)
    movable = not (existing.busy or existing.pinned)
    devices = [p.device for p in spec.placements]
    here = existing.placement.device
    # Not a device it failed on: its own spec leaves those out.
    tried = {p.device for p in existing.spec.placements}
    earlier = [
        p
        for p in spec.placements[
            : devices.index(here) if here in devices else len(devices)
        ]
        if p.device in tried
    ]
    kind = hardware.kind(here)
    reasons = []
    for group in _by_kind(earlier):
        if hardware.kind(group[0].device) == kind:
            continue
        found = []
        for placement in group:
            if any(
                readings[d] is None
                for d in ledger.needs(placement, placement.need.min_mb)
            ):
                continue
            rung = _ladder(
                placement, instances, readings, now, warm_for, gone=existing
            )
            if rung is not None:
                found.append(rung)
                continue
            shortfalls = _never_fits(placement, instances, readings, existing)
            if shortfalls:
                reasons.append(_refusal(shortfalls, called))
        if found and not movable:
            return keep
        if found:
            best = min(found, key=_rung)
            return _restart(
                best,
                existing,
                spec,
                f"{best.placement.device} can hold it",
                f"Restarting on {called(best.placement.device)}, which has "
                "room for it again, so that it runs faster.",
            )
    if reasons and here == "cpu":
        # Why this request stays on the CPU: what it loaded for may have
        # needed more (`Instance.notes` keeps that load's note).
        why = "; ".join(reasons)
        note = ledger.Note("cpu", f"Runs on the CPU, slowly: {why}.")
        keep = dataclasses.replace(keep, notes=(note,))
    if not (
        movable and existing.short and existing.placement.need.regrows
    ) or awaited(existing, instances, now, warm_for):
        return keep
    found = _ladder(
        existing.placement,
        instances,
        readings,
        now,
        warm_for,
        gone=existing,
    )
    if (
        found is None
        or found.victims
        or found.grant_mb < _REGROW * existing.reserved_mb
    ):
        return keep
    restart = _restart(
        found,
        existing,
        existing.spec,
        f"it can have {_gb(found.grant_mb)} instead of "
        f"{_gb(existing.reserved_mb)}",
        "Restarting with more memory, so that it runs faster.",
    )
    return dataclasses.replace(restart, fallback=existing)


def _short(
    spec: ledger.LoadSpec, asked: ledger.Placement, existing: ledger.Instance
) -> bool:
    """Whether a request placed as `asked` needs more than `existing` holds.

    Only at the same want of the model alone (`LoadSpec.plain`, without
    what merged LoRAs add to it): a different one is what its variant was
    seen to hold since it loaded (`ledger.Engine.learns`), not what this
    request needs, and counts from its next load.
    """
    if _own_want(spec, asked.device) != _own_want(existing.spec, asked.device):
        return False
    if existing.reserved_mb < asked.need.min_mb:
        return True
    return any(
        mb > ledger.held(existing, device)
        for device, mb in ledger.needs(asked, existing.reserved_mb).items()
    )


def _own_want(spec: ledger.LoadSpec, device: str) -> int | None:
    """The want of `spec`'s model alone on `device`, if it may run there."""
    return next(
        (
            p.need.want_mb
            for p in (spec.plain or spec).placements
            if p.device == device
        ),
        None,
    )


def _grow(
    spec: ledger.LoadSpec,
    asked: ledger.Placement | None,
    existing: ledger.Instance,
    instances: Sequence[ledger.Instance],
    readings: Mapping[str, ledger.Reading | None],
    now: float,
    warm_for: float,
    called: Callable[[str], str],
    *,
    remerge: bool = False,
) -> Plan:
    """Serves a request that needs more than `existing` holds (`plan()`).

    Unlike a restart to grow for speed, this request cannot run at all in
    what the instance holds: its memory is a need, the same as a first
    load's. So the restart is planned as a load with the instance counted
    as gone, unloading idle neighbours by the same rules, and refused only
    where it could never fit, before waiting for anything. Only on its own
    kind of device: a model on a GPU is never moved to the CPU, minutes a
    picture, for a request that could send fewer reference pictures.

    A request that merges LoRAs other than those `existing` was started
    for (`remerge`) always restarts it: its engine would keep their merged
    copy beside the other, and frees neither until it stops; but an engine
    that merged no set yet takes its first in place, where there is room
    for what it adds, as one started for it would hold the same. Nor does
    it grow in place where its engine keeps a set the request leaves out:
    its spec would no longer reserve it. A new set needs no more than the
    old did, beside the least it takes: while a model it left room for may
    come back (`awaited`), it restarts in what it held, and keeps leaving
    that room, rather than undo the share; a first set too, where in place
    it would take that room on its GPU, unless that restart does not fit
    either. Every way, only on the devices `existing` may still use.
    """
    if remerge:
        reason = "this request merges other LoRAs into its weights"
        said = (
            "Restarting for these LoRAs: it merges LoRAs into its weights "
            "and keeps every set it merged in memory until it restarts."
        )
    else:
        reason = (
            f"this request needs at least {_gb(asked.need.min_mb)} on "
            f"{asked.device}"
        )
        said = "Restarting with more memory, which this request needs."
    # Only on the devices it may still use: not one its engine failed on;
    # a request for none of them is planned as asked, as a load would be.
    tried = {p.device for p in existing.spec.placements}
    if own := tuple(p for p in spec.placements if p.device in tried):
        spec = dataclasses.replace(spec, placements=own)
    back = awaited(existing, instances, now, warm_for)
    first = bool(spec.merged) and not existing.spec.merged
    grown = None
    if asked is not None and (spec.merged == existing.spec.merged or first):
        grown = _grown(spec, asked, existing, instances, readings, 0)
        # A first set takes in place only what the room left on the GPU for
        # a model to come back spares, else a restart in what it held keeps
        # that room; where that restart does not fit, it grows in place.
        left = _left_for(back).get(asked.device, 0) if first else 0
        if grown is not None and (
            not left or _grown(spec, asked, existing, instances, readings, left)
        ):
            return grown
    capped = None
    if remerge and asked is not None and back:
        capped = _capped(spec, asked, existing, instances, readings)
        if capped is not None and not existing.busy:
            restart = _restart(capped, existing, spec, reason, said)
            capped = dataclasses.replace(restart, fallback=existing)
        elif capped is not None:
            capped = Plan(Step.WAIT)
    if capped is None and grown is not None:
        # In place all the same, it takes that room: it no longer leaves it.
        capped = dataclasses.replace(grown, room_for=())
    if capped is not None:
        return capped
    kind = hardware.kind(existing.placement.device)
    here = dataclasses.replace(
        spec,
        placements=tuple(
            p for p in spec.placements if hardware.kind(p.device) == kind
        ),
    )
    found = _load(here, instances, readings, now, warm_for, called, existing)
    if found.step is Step.REFUSE:
        return found
    if existing.busy or found.step is Step.WAIT:
        return Plan(Step.WAIT)
    restart = _restart(found, existing, spec, reason, said)
    return dataclasses.replace(restart, fallback=existing)


def _grown(
    spec: ledger.LoadSpec,
    asked: ledger.Placement,
    existing: ledger.Instance,
    instances: Sequence[ledger.Instance],
    readings: Mapping[str, ledger.Reading | None],
    left: int,
) -> Plan | None:
    """`existing` grown in place for `spec`, with `left` MiB spare beside.

    Only where its grant is enough and only what it holds beside it is
    short: no budget its engine is told. `left` is room on the grant's
    device kept for models that may come back.

    Returns:
        The plan, or None where that does not fit.
    """
    first = bool(spec.merged) and not existing.spec.merged
    placement, grant = _in_place(spec, asked, existing, first=first)
    held = ledger.needs(placement, grant)
    had = ledger.needs(existing.placement, existing.reserved_mb)
    if grant < placement.need.min_mb or any(
        held.get(d, 0) < mb for d, mb in had.items()
    ):
        return None
    more = {
        d: mb - ledger.held(existing, d)
        for d, mb in held.items()
        if mb > ledger.held(existing, d)
    }
    if any(readings[d] is None for d in more):
        return None
    room = _room(more, instances, readings)
    beside = {asked.device: left}
    if any(mb + beside.get(d, 0) > room[d] for d, mb in more.items()):
        return None
    own = tuple(
        placement if p.device == placement.device else p
        for p in spec.placements
    )
    spec = dataclasses.replace(spec, placements=own)
    return Plan(
        Step.REUSE, placement, grant, spec=spec, room_for=existing.room_for
    )


def _capped(
    spec: ledger.LoadSpec,
    asked: ledger.Placement,
    existing: ledger.Instance,
    instances: Sequence[ledger.Instance],
    readings: Mapping[str, ledger.Reading | None],
) -> Plan | None:
    """A load for another set in what `existing` held, keeping its room.

    Returns:
        The plan, or None where it does not fit.
    """
    grant = min(
        asked.need.want_mb, max(existing.reserved_mb, asked.need.min_mb)
    )
    devices = ledger.needs(asked, grant)
    if any(readings[d] is None for d in devices):
        return None
    room = _room(devices, instances, readings, [existing])
    if any(mb > room[d] for d, mb in devices.items()):
        return None
    step = Step.SHRINK if grant < asked.need.want_mb else Step.FREE
    return Plan(step, asked, grant, room_for=existing.room_for)


def _in_place(
    spec: ledger.LoadSpec,
    asked: ledger.Placement,
    existing: ledger.Instance,
    *,
    first: bool,
) -> tuple[ledger.Placement, int]:
    """What `existing` holds grown in place for `spec`, and at what grant.

    The larger of the least and RAM it holds and those the request asks,
    so that a model grown for reference pictures keeps them until it
    unloads (`_grow` checks it holds no less anywhere); its `first` set of
    merged LoRAs adds what it adds to the model alone, the grant included
    (`sdcpp.for_loras`): outside the budget its engine was told, as one
    started for the set would have it.
    """
    need, had = asked.need, existing.placement.need
    adds = dict.fromkeys(("want_mb", "min_mb", "ram_mb"), 0)
    if first:
        alone = next(
            p.need for p in spec.plain.placements if p.device == asked.device
        )
        adds = {k: getattr(need, k) - getattr(alone, k) for k in adds}
    grown = dataclasses.replace(
        need,
        **{
            k: max(getattr(need, k), getattr(had, k) + v)
            for k, v in adds.items()
        },
    )
    if None not in (need.min_ram_mb, had.min_ram_mb):
        added = adds["ram_mb"]
        least = max(need.min_ram_mb, had.min_ram_mb + added)
        grown = dataclasses.replace(grown, min_ram_mb=least)
    placement = dataclasses.replace(asked, need=grown)
    return placement, existing.reserved_mb + adds["want_mb"]


def _left_for(back: Sequence[ledger.Instance]) -> dict[str, int]:
    """The memory models that may come back take at their least (`_beside`)."""
    left = {}
    for i in back:
        device = i.placement.device
        if hardware.kind(device) != "cpu" and device not in left:
            left[device] = _UNLISTED_MB
        for d, mb in ledger.needs(i.placement, i.placement.need.min_mb).items():
            left[d] = left.get(d, 0) + mb
    return left


def _restart(
    found: Plan,
    existing: ledger.Instance,
    spec: ledger.LoadSpec,
    reason: str,
    said: str,
) -> Plan:
    """Returns `found` as a restart that stops `existing` first.

    Args:
        found: The rung found for the restart.
        existing: The instance it replaces.
        spec: What it restarts as: `found.placement` is one of its own.
        reason: Why, for the log.
        said: Why, for the people waiting for it: a `restarted` note.
    """
    return dataclasses.replace(
        found,
        step=Step.RESTART,
        victims=(existing, *found.victims),
        notes=(*found.notes, ledger.Note("restarted", said)),
        reason=reason,
        spec=spec,
    )


def _room(
    devices: Iterable[str],
    instances: Sequence[ledger.Instance],
    readings: Mapping[str, ledger.Reading | None],
    going: Sequence[ledger.Instance] = (),
) -> dict[str, int]:
    """Returns the MiB free per device once `going` have gone."""
    out = {}
    for d in devices:
        reading = readings[d]
        freed = sum(reading.frees_mb.get(i.key, 0) for i in going)
        held = sum(ledger.held(i, d) for i in instances if i not in going)
        out[d] = min(reading.sure_mb + freed, reading.reach_mb) - held
    return out


def _ladder(
    placement: ledger.Placement,
    instances: Sequence[ledger.Instance],
    readings: Mapping[str, ledger.Reading | None],
    now: float,
    warm_for: float,
    *,
    gone: ledger.Instance | None = None,
) -> Plan | None:
    """Walks free, evict cold, shrink and evict warm on one placement.

    Args:
        placement: Where.
        instances: Every instance in the ledger.
        readings: Device readings; those `placement` needs are readable.
        now: Clock time.
        warm_for: Seconds an idle instance stays warm.
        gone: An instance counted as stopped: what a restart of `gone`
            could have now.

    Returns:
        The first rung that fits, or None if it must wait or never fits.
    """
    need, device = placement.need, placement.device
    devices = ledger.needs(placement, need.min_mb)

    def free(victims: Sequence[ledger.Instance]) -> dict[str, int]:
        """Returns the MiB free per device once `victims` (and `gone`) go."""
        going = [*victims] if gone is None else [gone, *victims]
        return _room(devices, instances, readings, going)

    idle = sorted(
        (
            i
            for i in instances
            if ledger.idle(i) and not i.pinned and i is not gone
        ),
        key=lambda i: i.last_used,
    )
    cold = [i for i in idle if now - i.last_used >= warm_for]
    victims = pick_victims(ledger.needs(placement, need.want_mb), free, cold)
    if victims is not None:
        step = Step.EVICT if victims else Step.FREE
        return Plan(step, placement, need.want_mb, tuple(victims))
    # Short of its want. One that runs in less first has every cold
    # instance on its device go, since each MiB they free is speed; then
    # idle ones go, least recently used (so cold) first, until some grant
    # fits: on the device, and in RAM with what the device leaves out.
    victims = []
    if need.min_mb < need.want_mb and free([])[device] < need.want_mb:
        victims = [i for i in cold if ledger.held(i, device)]
    left = [i for i in idle if i not in victims]
    while True:
        room = free(victims)
        grant = max(need.min_mb, min(need.want_mb, room[device]))
        short = [
            d
            for d, mb in ledger.needs(placement, grant).items()
            if mb > room[d]
        ]
        if short and grant < need.want_mb:
            # More on the device also leaves less to keep in RAM.
            short.append(device)
        if not short:
            warm = [i for i in victims if now - i.last_used < warm_for]
            if not warm:
                return Plan(Step.SHRINK, placement, grant, tuple(victims))
            grant, back = _beside(placement, grant, room, warm)
            return Plan(
                Step.EVICT_WARM,
                placement,
                grant,
                tuple(victims),
                room_for=back,
            )
        victim = next(
            (i for i in left if any(ledger.held(i, d) for d in short)), None
        )
        if victim is None:
            return None
        left.remove(victim)
        victims.append(victim)


def _beside(
    placement: ledger.Placement,
    grant: int,
    room: Mapping[str, int],
    warm: Sequence[ledger.Instance],
) -> tuple[int, tuple[ledger.Instance, ...]]:
    """Leaves room for warm instances a load evicts to come back beside it.

    They are likely asked for again soon: taking all they held would evict
    them back and forth at every turn. Where all fit at their least, on
    the device and in RAM, the load takes what that leaves, and they come
    back shrunk next to it.

    Returns:
        The grant, and the instances it leaves room for: what they leave
        on the device at their least, less than `grant`; or `grant` and
        none, where they would not all fit beside it at the placement's
        least.
    """
    need, device = placement.need, placement.device
    back = tuple(i for i in warm if i.placement.device == device)
    unlisted = 0 if hardware.kind(device) == "cpu" else _UNLISTED_MB
    smaller = (
        room[device] - unlisted - sum(i.placement.need.min_mb for i in back)
    )
    if smaller < need.min_mb or smaller >= grant:
        return grant, ()
    held = ledger.needs(placement, smaller)
    for i in back:
        for d, mb in ledger.needs(i.placement, i.placement.need.min_mb).items():
            held[d] = held.get(d, 0) + mb
    if any(mb > room.get(d, 0) for d, mb in held.items()):
        return grant, ()
    return smaller, back


@dataclasses.dataclass(frozen=True)
class _Shortfall:
    """A device that can never hold what a placement needs there.

    Attributes:
        device: The device.
        need_mb: What the placement needs there at the largest grant the
            device allows, which leaves the least in RAM.
        least: Whether `need_mb` is less than its want: the least it runs
            in.
        room_mb: What the device has for it for good.
        held_mb: What stands in the way, by cause (`Plan.causes`), where
            the device would hold it without them; else empty.
    """

    device: str
    need_mb: int
    least: bool
    room_mb: int
    held_mb: dict[str, int]


def _never_fits(
    placement: ledger.Placement,
    instances: Sequence[ledger.Instance],
    readings: Mapping[str, ledger.Reading | None],
    gone: ledger.Instance | None = None,
) -> list[_Shortfall]:
    """Finds the devices that can never hold a placement, if any.

    Each can if some grant from its least to its want fits, next to pinned
    instances, other programs and engines Bloom could not stop, once every
    other instance has gone (`Reading.reach_mb`). `gone`, the instance a
    restart replaces, is not in the way, pinned or not.

    Returns:
        One shortfall per device too small; none if the placement only has
        to wait.
    """
    need = placement.need
    pinned = {
        device: sum(
            ledger.held(i, device)
            for i in instances
            if i.pinned and i is not gone
        )
        for device in ledger.needs(placement, need.min_mb)
    }
    rooms = {d: readings[d].reach_mb - mb for d, mb in pinned.items()}
    grant = max(need.min_mb, min(need.want_mb, rooms[placement.device]))
    shortfalls = []
    for device, mb in ledger.needs(placement, grant).items():
        room = rooms[device]
        if mb <= room:
            continue
        reading = readings[device]
        held = {
            "others": reading.others_mb,
            "stray": reading.stray_mb,
            "pinned": pinned[device],
        }
        # Any pinned amount is worth naming: unpinning frees it.
        held = {
            cause: held_mb
            for cause, held_mb in held.items()
            if held_mb >= _NOTABLE_MB or (cause == "pinned" and held_mb)
        }
        shortfalls.append(
            _Shortfall(
                device=device,
                need_mb=mb,
                least=device == placement.device and mb < need.want_mb,
                room_mb=room,
                held_mb=held if mb <= room + sum(held.values()) else {},
            )
        )
    return shortfalls


def _refusal(
    shortfalls: Sequence[_Shortfall], called: Callable[[str], str]
) -> str:
    """Says why devices can never hold a placement, one clause each."""
    clauses = []
    for shortfall in shortfalls:
        need, room = _amounts(shortfall.need_mb, shortfall.room_mb)
        amount = ("at least " if shortfall.least else "") + need
        where = (
            "of RAM"
            if shortfall.device == "cpu"
            else f"on {called(shortfall.device)}"
        )
        if shortfall.held_mb:
            by = " and ".join(
                _HELD_BY[cause].format(_gb(mb))
                for cause, mb in shortfall.held_mb.items()
            )
            clauses.append(
                f"it needs {amount} {where}, where {by}, leaving {room}"
            )
        else:
            clauses.append(
                f"it needs {amount} {where}, which has {room} for models"
            )
    return "; ".join(clauses)


def _namer(names: Mapping[str, str] | None) -> Callable[[str], str]:
    """Returns what people call a device, as named or as its kind says."""
    return lambda device: (names or {}).get(device) or hardware.called(device)


def _amounts(need_mb: int, room_mb: int) -> tuple[str, str]:
    """Says what is needed and what there is, in MiB if GB reads the same.

    Ten MiB short must not read as needing 11.1 GB where there is 11.1 GB.
    """
    if _gb(need_mb) == _gb(room_mb):
        return f"{need_mb:,} MiB", f"{room_mb:,} MiB"
    return _gb(need_mb), _gb(room_mb)


def _gb(mb: int) -> str:
    return f"{mb / 1024:.1f} GB"
