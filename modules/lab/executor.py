"""Runs a workflow: its nodes in order, one at a time, with a cache.

Each node gets its literals and what the nodes feeding it made. A node
whose inputs are the same as before reuses its earlier result (`CACHED`
types only); one fed by a node that failed is skipped, and the rest of the
workflow goes on. Every step is an event in the run's log.
"""

import asyncio
import dataclasses
import datetime
import hashlib
import json
import logging
from typing import Any

import bloom_sdk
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
# Nodes asked again only with a seed: without one, each run should differ.
_SEEDED = frozenset({"model.chat", "model.generate_image"})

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
    return output.value


def _signature(output: runlog.Output) -> Any:
    """What of an output a cache key holds: a picture by its hash."""
    return output.id if isinstance(output, runlog.ImageOutput) else output.value


def _prepare(
    node: workflow.Node, made: dict[str, dict[str, runlog.Output]]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """A node's input values, and what of them its cache key holds."""
    values: dict[str, Any] = {}
    signature: dict[str, Any] = {}
    for name, spec in workflow.inputs_of(node).items():
        given = node.inputs.get(name)
        if isinstance(given, workflow.Link):
            output = made[given.from_][given.output]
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


def _key(
    user_id: str, node: workflow.Node, signature: dict[str, Any], variant: Any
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


async def execute(app: bloom_sdk.Module, job: Job) -> bool:
    """Runs a workflow's nodes, up to the job's target, into its log.

    Cancelling it cancels the node at work, which says so in the log.

    Returns:
        Whether every node ran or was cached.
    """
    log, user_id, document = job.log, job.user_id, job.document
    variants = await _variants(app)
    made: dict[str, dict[str, runlog.Output]] = {}
    for node_id in workflow.order(document, job.target):
        node = document.nodes[node_id]
        spec = workflow.TYPES[node.type]
        if any(link.from_ not in made for _, link in workflow.links(node)):
            await log.append(runlog.NodeEvent(node=node_id, state="skipped"))
            continue
        values, signature = _prepare(node, made)
        if node.type == "lab.seed" and values["seed"] is None:
            values["seed"] = signature["seed"] = nodes.draw_seed()
        key = None
        if node.type in nodes.CACHED and not (
            node.type in _SEEDED and values["seed"] is None
        ):
            key = _key(user_id, node, signature, variants.get(spec.slot or ""))
            found = await _cached(app, user_id, key)
            if found is not None:
                made[node_id] = found
                await log.append(
                    runlog.NodeEvent(
                        node=node_id, state="cached", outputs=found
                    )
                )
                continue
        await log.append(runlog.NodeEvent(node=node_id, state="running"))

        def tell(progress: float | None, text: str | None, node_id=node_id):
            log.tell(
                runlog.NodeEvent(
                    node=node_id, state="running", progress=progress, text=text
                )
            )

        context = nodes.Context(app, user_id, job.workflow_id, tell)
        try:
            outputs = await _run(context, log, node_id, node, values)
        except asyncio.CancelledError:
            await log.append(runlog.NodeEvent(node=node_id, state="cancelled"))
            raise
        except Exception as e:
            if not isinstance(
                e,
                nodes.NodeError | bloom_sdk.BloomError | bloom_sdk.ProblemError,
            ):
                _logger.exception("Node %s (%s) failed.", node_id, node.type)
            failed = nodes.failure(e)
            await log.append(
                runlog.NodeEvent(
                    node=node_id,
                    state="failed",
                    error=runlog.Failure(
                        code=failed.code, detail=failed.detail
                    ),
                )
            )
            continue
        made[node_id] = outputs
        if key is not None:
            await _remember(app, user_id, key, outputs)
        await log.append(
            runlog.NodeEvent(node=node_id, state="done", outputs=outputs)
        )
    return len(made) == len(workflow.order(document, job.target))


async def _run(
    context: nodes.Context,
    log: runlog.Log,
    node_id: str,
    node: workflow.Node,
    values: dict[str, Any],
) -> dict[str, runlog.Output]:
    """Runs a node, waiting while its model is busy, within the limits.

    Bloom slows down rather than fails: a model with too much work is
    asked again, its node `waiting` meanwhile, for up to `WAIT_MOST`.
    """
    waited, wait = 0.0, WAIT_FIRST
    while True:
        try:
            outputs = await nodes.RUNS[node.type](context, values)
            break
        except bloom_sdk.BloomError as e:
            if not nodes.busy(e) or waited >= WAIT_MOST:
                raise
        await log.append(runlog.NodeEvent(node=node_id, state="waiting"))
        await asyncio.sleep(wait)
        waited += wait
        wait = min(wait * 2, WAIT_LONGEST)
        await log.append(runlog.NodeEvent(node=node_id, state="running"))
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
