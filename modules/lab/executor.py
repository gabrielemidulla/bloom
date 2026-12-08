"""Runs a workflow: its nodes in order, one at a time, with a cache.

Each node gets its literals and what the nodes feeding it made. A node
whose inputs are the same as before reuses its earlier result (types
`cached` only); one fed by a node that failed is skipped, and the rest of the
workflow goes on. Every step is an event in the run's log.

Classic nodes that give only handles (a model, a latent) do not run on
their own: the VAE Decode they feed runs them, as one call to the model
manager (`workflow.segment`), and its events are theirs too.
"""

import asyncio
import base64
from collections.abc import Container
import dataclasses
import datetime
import hashlib
import json
import logging
import math
from typing import Any

import bloom_sdk
from bloom_sdk import inference
import pydantic

import nodes
import runlog
import workflow

# How long a node's result is kept for its person.
KEPT = datetime.timedelta(days=1)
# A model too busy for a node is asked again after a wait that doubles
# from the first to the longest, until the node has waited the most.
WAIT_FIRST = 2.0
WAIT_LONGEST = 30.0
WAIT_MOST = 600.0
# How the model manager folds a segment into one picture request. Raised
# when that changes what a segment draws, so no picture drawn the old way
# is reused: 2 keeps the steps of a partial denoise as ComfyUI does, 3
# folds a second KSampler, masks, CLIP layers and shifts.
_FOLD = 3

_logger = logging.getLogger(__name__)


async def _variants(app: bloom_sdk.Module) -> dict[str, str | None]:
    """The variant serving each of the module's slots, as core plans it."""
    try:
        response = await app.core.request("GET", "/module/models")
    except bloom_sdk.BloomError:
        return {}
    return {
        slot["slot"]: slot.get("variant") for slot in response.json()["slots"]
    }


def _value(output: runlog.Output, into: workflow.InputSpec) -> Any:
    """An output as the input it feeds takes it."""
    if isinstance(output, runlog.ImageOutput):
        return output
    if into.type == "text" and isinstance(output, runlog.NumberOutput):
        number = output.value
        return str(int(number)) if number.is_integer() else str(number)
    if (
        isinstance(output, runlog.NumberOutput)
        and into.field is not None
        and into.field.integer
    ):
        return int(output.value)
    return output.value


def _signature(output: runlog.Output) -> Any:
    """What of an output a cache key holds: a picture by its hash."""
    return output.id if isinstance(output, runlog.ImageOutput) else output.value


def _check_number(
    node_id: str,
    link: workflow.Link,
    output: runlog.Output,
    into: workflow.InputSpec,
) -> None:
    """Refuses a number a link gives that its input would refuse typed."""
    if not isinstance(output, runlog.NumberOutput) or (
        into.field is None or into.field.kind != "number"
    ):
        return
    value = output.value
    if into.field.integer and math.isfinite(value):
        # A linked number is cut to a whole one, as `_value` does.
        value = int(value)
    if problem := workflow.number_problem(into, value):
        given = output.value
        shown = f"{given:,.0f}" if float(given).is_integer() else f"{given:g}"
        raise nodes.NodeError(
            "invalid_value",
            f"{problem} “{link.from_}” gives it {shown}: change "
            "what it gives, or put a step between them.",
            node_id,
        )


def _prepare(
    node_id: str,
    node: workflow.Node,
    made: dict[str, dict[str, runlog.Output]],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """A node's input values, and what of them its cache key holds."""
    values: dict[str, Any] = {}
    signature: dict[str, Any] = {}
    for name, spec in workflow.inputs_of(node).items():
        given = node.inputs.get(name)
        if isinstance(given, workflow.Link) and spec.type in workflow.HANDLES:
            # Inside the segment's one call: see `_segment`.
            values[name] = signature[name] = given
            continue
        if isinstance(given, workflow.Link):
            output = made[given.from_][given.output]
            _check_number(node_id, given, output, spec)
            values[name] = _value(output, spec)
            signature[name] = _signature(output)
            continue
        if given is None or given == "":
            given = spec.field.default if spec.field else None
        if (
            isinstance(given, float)
            and spec.field is not None
            and spec.field.integer
        ):
            given = int(given)
        values[name] = given
        signature[name] = given
    return values, signature


def _segment(
    document: workflow.WorkflowIn,
    members: list[str],
    made: dict[str, dict[str, runlog.Output]],
    seeds: dict[str, int],
) -> tuple[dict[str, Any], list[Any], dict[str, int | None]]:
    """A segment's one call to the model manager.

    Args:
        document: The workflow.
        members: The segment's nodes, the VAE Decode last.
        made: What the nodes run so far made.
        seeds: The seeds drawn this run, by KSampler: one KSampler is one
            latent, however many VAE Decodes take it. A KSampler that
            samples what another made has that one's seed, as the model
            manager draws both passes with one.

    Returns:
        The graph the model manager takes; what of it a cache key holds,
        each member by its place rather than its id, so renaming a node
        keeps its result; and the seeds the Lab drew, by KSampler.
    """
    graph: dict[str, Any] = {}
    signature: list[Any] = []
    place = {member: index for index, member in enumerate(members)}
    drawn: dict[str, int | None] = {}
    first = _first_passes(document, members)
    prepared = {
        member: _prepare(member, document.nodes[member], made)
        for member in members
    }
    # As set on the nodes, before any is drawn.
    set_seeds = {
        member: values.get("seed") for member, (values, _) in prepared.items()
    }
    for member in members:
        node = document.nodes[member]
        values, signed = prepared[member]
        # Drawn here rather than by the model manager, so the node can say
        # which seed it was and the person can keep it.
        if workflow.TYPES[node.type].seeded and values["seed"] is None:
            root = first.get(member, member)
            given = [
                set_seeds[each]
                for each in (root, *[m for m, r in first.items() if r == root])
            ]
            seed = next((each for each in given if each is not None), None)
            if seed is None:
                if root not in seeds:
                    seeds[root] = nodes.draw_seed()
                seed = drawn[member] = seeds[root]
            values["seed"] = seed
            # Keyed by the seed drawn: Keep then finds the picture it drew.
            signed["seed"] = seed
        inputs: dict[str, Any] = {}
        for name, value in values.items():
            if isinstance(value, workflow.Link):
                inputs[name] = value.model_dump(by_alias=True)
                signed[name] = [place[value.from_], value.output]
            elif value is not None:
                inputs[name] = value
        graph[member] = {"type": node.type, "inputs": inputs}
        version = workflow.TYPES[node.type].version
        signature.append([node.type, version, signed])
    return graph, [_FOLD, *signature], drawn


def _first_passes(
    document: workflow.WorkflowIn, members: list[str]
) -> dict[str, str]:
    """Each KSampler that samples another's latent, and that other one."""
    found: dict[str, str] = {}
    for member in members:
        if document.nodes[member].type != "sd.sampler":
            continue
        latent = document.nodes[member].inputs.get("latent_image")
        while isinstance(latent, workflow.Link):
            source = document.nodes[latent.from_]
            if source.type == "sd.sampler":
                found[member] = found.get(latent.from_, latent.from_)
                break
            latent = (
                source.inputs.get("samples") if _passes_on(source) else None
            )
    return found


def _samplers(document: workflow.WorkflowIn, members: list[str]) -> list[str]:
    """A segment's KSamplers in the order they sample: a first pass first."""
    second = _first_passes(document, members)
    samplers = [m for m in members if document.nodes[m].type == "sd.sampler"]
    return sorted(samplers, key=lambda member: member in second)


class _Live:
    """Shows a call's progress and previews on the node that samples.

    A segment's KSamplers sample in turn, its first pass then the one that
    samples that latent again: the engine's `sampling_pass` 1 and 2, and
    halves of its progress. A call without a KSampler (Generate image,
    Chat) shows them on its node. Once previews come they say how far a
    pass is, step by step. A KSampler already done, in a segment before
    that shares it, is not opened again: its pass shows on the node that
    called.
    """

    def __init__(
        self,
        log: runlog.Log,
        node_id: str,
        samplers: list[str],
        settled: Container[str] = (),
    ) -> None:
        self._log = log
        self._node = node_id
        self._nodes = samplers or [node_id]
        self._settled = settled
        self._at = 0
        self._seen = False

    def tell(self, progress: float | None, text: str | None) -> None:
        """Hands on the fraction done and the text so far."""
        if self._seen and text is None:
            return
        if progress is None or len(self._nodes) == 1:
            self._say(self._at, progress=progress, text=text)
            return
        share = progress * len(self._nodes)
        at = min(int(share), len(self._nodes) - 1)
        self._move(at)
        self._say(at, progress=min(share - at, 1.0), text=text)

    def show(self, preview: inference.ImagePreview) -> None:
        """Hands on a preview, on the KSampler of its pass."""
        self._seen = True
        at = preview.sampling_pass - 1
        if not 0 <= at < len(self._nodes):
            at = 0
        self._move(at)
        data = base64.b64encode(preview.data).decode()
        self._say(
            at,
            progress=preview.step / preview.total_steps,
            preview=runlog.Preview(
                data=f"data:{preview.media_type};base64,{data}",
                step=preview.step,
                total_steps=preview.total_steps,
            ),
        )

    def _move(self, at: int) -> None:
        """Says the passes before `at` are done, once."""
        for done in range(self._at, at):
            self._say(done, progress=1.0)
        self._at = max(self._at, at)

    def _say(self, at: int, **told: object) -> None:
        node = self._nodes[at]
        if node in self._settled:
            node = self._node
        self._log.tell(runlog.NodeEvent(node=node, state="running", **told))


def _passes_on(node: workflow.Node) -> bool:
    """Whether a node changes a latent between two KSamplers.

    An upscale or a mask: it takes a latent `samples` and gives a latent.
    """
    spec = workflow.TYPES[node.type]
    return any(
        each.name == "samples" and each.type == "latent" for each in spec.inputs
    ) and any(each.type == "latent" for each in spec.outputs)


def _key(
    user_id: str, node: workflow.Node, signature: Any, variant: Any
) -> str:
    material = {
        "user": user_id,
        "type": node.type,
        # The code's version, not the saved node's: what runs is the code.
        "version": workflow.TYPES[node.type].version,
        "variant": variant,
        "inputs": signature,
    }
    return hashlib.sha256(
        json.dumps(material, sort_keys=True).encode()
    ).hexdigest()


def _drawn_key(
    user_id: str,
    node: workflow.Node,
    signature: dict[str, Any],
    variant: Any,
    outputs: dict[str, runlog.Output],
) -> str | None:
    """The key of what a node made with the seed its model drew.

    The key it would have had with that seed set, so Keep reuses it.
    """
    seed = outputs.get("seed")
    if seed is None:
        return None
    # As a seed set on the node is signed: whole.
    given = _value(seed, workflow.inputs_of(node)["seed"])
    return _key(user_id, node, {**signature, "seed": given}, variant)


@dataclasses.dataclass(eq=False)
class Job:
    """What a run does.

    Attributes:
        id: The run's id.
        user_id: Whose run it is.
        workflow_id: Its workflow.
        document: The workflow as it was when the run started.
        target: The node it runs up to; all when None.
        log: Its events.
    """

    id: str
    user_id: str
    workflow_id: str
    document: workflow.WorkflowIn
    target: str | None
    log: runlog.Log


class _Events:
    """A run's node events, a segment's members at a time."""

    def __init__(self, log: runlog.Log) -> None:
        self._log = log
        # A node an earlier segment settled, such as a Load Checkpoint two
        # decodes share, is left as it was.
        self._settled: set[str] = set()

    def open(self, members: list[str]) -> list[str]:
        """The members no earlier segment settled."""
        return [m for m in members if m not in self._settled]

    async def __call__(
        self,
        members: list[str],
        state: runlog.NodeState,
        outputs: dict[str, runlog.Output] | None = None,
        drawn: dict[str, int | None] | None = None,
        notes: list[str] | None = None,
    ) -> None:
        """Says a segment's state on each of its members.

        What the segment made, and its model's notes, are its last node's,
        the one that called; a KSampler's is the seed the Lab drew for it.
        """
        for member in self.open(members):
            if state in {"done", "cached"}:
                self._settled.add(member)
            given, said = outputs, notes or None
            if member != members[-1]:
                said = None
                seed = (drawn or {}).get(member)
                given = None
                if seed is not None:
                    given = {"seed": runlog.NumberOutput(value=seed)}
            await self._log.append(
                runlog.NodeEvent(
                    node=member, state=state, outputs=given, notes=said
                )
            )


def _planned(job: Job) -> tuple[workflow.WorkflowIn, str | None]:
    """What a run runs, and up to which node.

    Reroutes are no steps: each link through one takes from what feeds
    it, and a run up to one runs up to that.
    """
    target = job.target and workflow.through(job.document, job.target)
    return workflow.bypass(job.document), target


async def execute(app: bloom_sdk.Module, job: Job) -> bool:
    """Runs a workflow's nodes, up to the job's target, into its log.

    Cancelling it cancels the node at work, which says so in the log.

    Returns:
        Whether every node ran or was cached.
    """
    log, user_id = job.log, job.user_id
    document, target = _planned(job)
    variants = await _variants(app)
    made: dict[str, dict[str, runlog.Output]] = {}
    drawn_seeds: dict[str, int] = {}
    each = _Events(log)

    for node_id in workflow.order(document, target):
        node = document.nodes[node_id]
        spec = workflow.TYPES[node.type]
        if spec.folded:
            continue
        members = workflow.segment(document, node_id)
        if not _ready(document, members, made):
            await each(members, "skipped")
            continue
        try:
            values, signature, drawn = _call(
                document, members, made, drawn_seeds
            )
        except nodes.NodeError as e:
            await _fail(log, each, members, node_id, e)
            continue
        variant = variants.get(spec.slot or "")
        # A seed the model will draw is not known yet: nothing to look up.
        known = None not in drawn.values()
        key = None
        if spec.cached and known:
            key = _key(user_id, node, signature, variant)
            found = await _cached(app, user_id, key)
            if found is not None:
                made[node_id] = found
                await each(members, "cached", found)
                continue
        await each(members, "running")
        live = _Live(
            log,
            node_id,
            _samplers(document, members),
            set(members) - set(each.open(members)),
        )
        context = nodes.Context(
            app, user_id, job.workflow_id, live.tell, live.show
        )
        try:
            outputs = await _run(context, log, each.open(members), node, values)
        except asyncio.CancelledError:
            await each(members, "cancelled")
            raise
        except Exception as e:
            if not isinstance(
                e,
                nodes.NodeError | bloom_sdk.BloomError | bloom_sdk.ProblemError,
            ):
                _logger.exception("Node %s (%s) failed.", node_id, node.type)
            await _fail(log, each, members, node_id, nodes.failure(e))
            continue
        made[node_id] = outputs
        if spec.cached and not known:
            key = _drawn_key(user_id, node, signature, variant, outputs)
        if key is not None:
            await _remember(app, user_id, key, outputs)
        await each(members, "done", outputs, drawn, context.notes)
    return all(
        node_id in made
        for node_id in workflow.order(document, target)
        if not workflow.TYPES[document.nodes[node_id].type].folded
    )


async def _fail(
    log: runlog.Log,
    each: _Events,
    members: list[str],
    node_id: str,
    failed: nodes.NodeError,
) -> None:
    """Says a node failed, and that the rest of its segment was skipped."""
    # The node the error names, else the one that called.
    at = failed.node if failed.node in members else node_id
    await each([m for m in members if m != at], "skipped")
    error = runlog.Failure(code=failed.code, detail=failed.detail)
    await log.append(runlog.NodeEvent(node=at, state="failed", error=error))


def _call(
    document: workflow.WorkflowIn,
    members: list[str],
    made: dict[str, dict[str, runlog.Output]],
    seeds: dict[str, int],
) -> tuple[dict[str, Any], Any, dict[str, int | None]]:
    """What a node, or a segment as one `graph`, is called with.

    Returns:
        Its input values, what of them its cache key holds, and the nodes
        that draw a seed of their own: with the seed the Lab drew, or None
        when the node draws it itself.
    """
    if len(members) > 1:
        graph, signature, drawn = _segment(document, members, made, seeds)
        return {"graph": graph}, signature, drawn
    node = document.nodes[members[0]]
    values, signature = _prepare(members[0], node, made)
    if node.type == "lab.seed" and values["seed"] is None:
        values["seed"] = signature["seed"] = nodes.draw_seed()
    fresh = workflow.TYPES[node.type].seeded and values["seed"] is None
    return values, signature, {members[0]: None} if fresh else {}


def _ready(
    document: workflow.WorkflowIn,
    members: list[str],
    made: dict[str, dict[str, runlog.Output]],
) -> bool:
    """Whether what a segment takes from outside it was made.

    Handles are made inside its call; only data must be ready.
    """
    for member in members:
        node = document.nodes[member]
        inputs = workflow.inputs_of(node)
        for name, link in workflow.links(node):
            if inputs[name].type not in workflow.HANDLES and (
                link.from_ not in made
            ):
                return False
    return True


async def _run(
    context: nodes.Context,
    log: runlog.Log,
    members: list[str],
    node: workflow.Node,
    values: dict[str, Any],
) -> dict[str, runlog.Output]:
    """Runs a node, waiting while its model is busy, within the limits.

    Bloom slows down rather than fails: a model with too much work is
    asked again, its node (each member of its segment) `waiting`
    meanwhile, for up to `WAIT_MOST`.
    """
    waited, wait = 0.0, WAIT_FIRST
    while True:
        try:
            outputs = await nodes.RUNS[node.type](context, values)
            break
        except bloom_sdk.BloomError as e:
            if not nodes.busy(e) or waited >= WAIT_MOST:
                raise
        for member in members:
            await log.append(runlog.NodeEvent(node=member, state="waiting"))
        await asyncio.sleep(wait)
        waited += wait
        wait = min(wait * 2, WAIT_LONGEST)
        for member in members:
            await log.append(runlog.NodeEvent(node=member, state="running"))
    if any(
        isinstance(output, runlog.TextOutput)
        and len(output.value) > workflow.MAX_MADE_TEXT
        for output in outputs.values()
    ):
        raise nodes.too_long()
    return outputs


_OUTPUTS = pydantic.TypeAdapter(dict[str, runlog.Output])


async def _cached(
    app: bloom_sdk.Module, user_id: str, key: str
) -> dict[str, runlog.Output] | None:
    since = datetime.datetime.now(datetime.UTC) - KEPT
    row = await app.db.fetchone(
        "SELECT outputs FROM results WHERE user_id = ? AND key = ? "
        "AND created_at >= ?",
        (user_id, key, since.isoformat()),
    )
    if row is None:
        return None
    outputs = _OUTPUTS.validate_json(row["outputs"])
    # A picture forgotten meanwhile makes the result useless.
    for output in outputs.values():
        if isinstance(output, runlog.ImageOutput) and not (
            await app.db.fetchone(
                "SELECT 1 FROM pictures WHERE user_id = ? AND id = ?",
                (user_id, output.id),
            )
        ):
            return None
    return outputs


async def _remember(
    app: bloom_sdk.Module,
    user_id: str,
    key: str,
    outputs: dict[str, runlog.Output],
) -> None:
    await app.db.execute(
        "INSERT OR REPLACE INTO results (user_id, key, outputs, created_at) "
        "VALUES (?, ?, ?, ?)",
        (
            user_id,
            key,
            _OUTPUTS.dump_json(outputs).decode(),
            datetime.datetime.now(datetime.UTC).isoformat(),
        ),
    )
