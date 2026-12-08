"""The Lab: wire models and small steps into workflows, and run them.

A workflow is a graph of nodes (workflow.py): model nodes over the Lab's
own slots, and Lab ops such as text templates, seeds and picture resizing.
Workflows are each person's items. A run belongs to this process, not to
the page that started it: it goes on when the page closes, and its events
(runlog.py) let any page follow it, from the start or from where it left.
One run works per person; a few more may wait. Pictures stay inside the
Lab (media.py): uploads, results and the gallery, per person.
"""

import asyncio
from collections.abc import AsyncIterator
import contextlib
import dataclasses
import datetime
import http
import logging
import time
from typing import Annotated, Any
import uuid

import bloom_sdk
from bloom_sdk import items
import fastapi
from fastapi import sse
import pydantic

import executor
import media
import packs
import runlog
import starters
import workflow

packs.register()

# Runs that may wait for a person's one working run.
_WAITING_PER_USER = 3
# How long a picture nothing uses is kept: its workflow may not be saved
# yet.
_UNUSED_PICTURE = datetime.timedelta(days=1)
# How often runs tidy what is past its time, in seconds: tidying reads
# every picture.
_TIDY_EVERY = 3600.0
# Uploads decoded at once: each may take about 150 MB while it is.
_UPLOADS_AT_ONCE = 2

_logger = logging.getLogger(__name__)


@dataclasses.dataclass(eq=False)
class _Run(executor.Job):
    """A run this process works on or holds waiting.

    Attributes:
        started: It has its turn: it no longer waits.
        stop_reason: What it ends as if it is cancelled.
        task: What runs it.
    """

    started: bool = False
    stop_reason: runlog.RunState = "cancelled"
    task: asyncio.Task[None] | None = None


_runs: dict[str, _Run] = {}
# A person's one working run holds their lock; the rest wait on it.
_turns: dict[str, asyncio.Lock] = {}
_uploads = asyncio.Semaphore(_UPLOADS_AT_ONCE)


@contextlib.asynccontextmanager
async def _lifespan(_: fastapi.FastAPI) -> AsyncIterator[None]:
    """Settles runs the module left when it stopped; stops its own at exit."""
    _runs.clear()
    _turns.clear()
    _logs.clear()
    rows = await app.db.fetchall(
        "SELECT id, user_id FROM runs WHERE state IN ('queued', 'running')"
    )
    for row in rows:
        log = await _new_log(row["id"])
        await _end(log, row["user_id"], "interrupted")
    await _tidy()
    yield
    for run in [*_runs.values()]:
        run.stop_reason = "interrupted"
        assert run.task is not None
        run.task.cancel()
    await asyncio.gather(
        *(run.task for run in [*_runs.values()] if run.task),
        return_exceptions=True,
    )


app = bloom_sdk.Module(title="Lab", lifespan=_lifespan)


class InvalidWorkflow(pydantic.BaseModel):
    """A problem document: the workflow has problems, node by node.

    Attributes:
        status: 422.
        code: `invalid_workflow`.
        detail: The first problem, for people.
        errors: Every problem, by node and input.
    """

    type: str = "about:blank"
    title: str = "Unprocessable Content"
    status: int = http.HTTPStatus.UNPROCESSABLE_CONTENT
    code: str = "invalid_workflow"
    detail: str
    errors: list[workflow.Problem]


class _InvalidError(Exception):
    def __init__(self, problems: list[workflow.Problem], running: bool):
        super().__init__()
        self.problems = problems
        self.running = running


async def _invalid(_: fastapi.Request, exc: Exception) -> fastapi.Response:
    assert isinstance(exc, _InvalidError)
    what = "is not ready to run" if exc.running else "cannot be saved"
    first = exc.problems[0].detail
    if len(exc.problems) > 1:
        what += f" ({len(exc.problems)} problems)"
    body = InvalidWorkflow(
        detail=f"The workflow {what}. {first}", errors=exc.problems
    )
    return fastapi.responses.JSONResponse(
        body.model_dump(mode="json"),
        status_code=body.status,
        media_type="application/problem+json",
    )


app.add_exception_handler(_InvalidError, _invalid)
_INVALID = {
    http.HTTPStatus.UNPROCESSABLE_CONTENT: {
        "model": InvalidWorkflow,
        "description": "The workflow has problems.",
    }
}


class Run(pydantic.BaseModel):
    """A run of a workflow.

    Attributes:
        id: Its id.
        workflow_id: The workflow it ran.
        target: The node it ran up to; null when it ran them all.
        state: `queued`, `running`, then `done`, `failed` (a node failed),
            `cancelled` or `interrupted` (the Lab stopped).
        created_at: When it was asked for.
        ended_at: When it ended.
        last_seq: Its last saved event.
    """

    id: str
    workflow_id: str
    target: str | None
    state: runlog.RunState
    created_at: datetime.datetime
    ended_at: datetime.datetime | None
    last_seq: int


class Workflow(workflow.WorkflowIn):
    """One of the person's workflows.

    Attributes:
        id: Its id.
        revision: Its revision: each save makes a new one.
        created_at: When it was made.
        updated_at: When it was last saved.
        last_run: Its latest run, whose events show its results.
    """

    id: str
    revision: int
    created_at: datetime.datetime
    updated_at: datetime.datetime
    last_run: Run | None


class WorkflowUpdate(workflow.WorkflowIn):
    """A workflow to save over the one saved.

    Attributes:
        revision: The revision it was made from; a newer one saved
            meanwhile refuses it (`workflow_changed`).
    """

    revision: int


class WorkflowSummary(pydantic.BaseModel):
    """A workflow, as listed.

    Attributes:
        id: Its id.
        name: Its name.
        updated_at: When it was last saved.
        state: Its latest run's state, if it ran.
    """

    id: str
    name: str
    updated_at: datetime.datetime
    state: runlog.RunState | None


class RunIn(pydantic.BaseModel):
    """What to run.

    Attributes:
        revision: The revision on the page; a newer one saved meanwhile
            refuses the run (`workflow_changed`), so what runs is what
            the person sees.
        to: Run only this node and the nodes it needs; all when null.
    """

    model_config = pydantic.ConfigDict(extra="forbid")

    revision: int
    to: workflow.NodeId | None = None


class Picture(pydantic.BaseModel):
    """A picture of the person's, kept in the Lab.

    Attributes:
        id: Its id, the SHA-256 of its PNG.
        width: Width in pixels.
        height: Height in pixels.
    """

    id: str
    width: int
    height: int


class MadeText(pydantic.BaseModel):
    """The whole of a text a node made.

    Attributes:
        text: Up to 100,000 characters.
    """

    text: str


class PictureIn(pydantic.BaseModel):
    """A picture to upload.

    Attributes:
        data: A PNG, JPEG or WebP, in base64 or as a `data:` URL.
    """

    data: Annotated[str, pydantic.StringConstraints(max_length=16_000_000)]


class GalleryPicture(pydantic.BaseModel):
    """A picture saved to the gallery.

    Attributes:
        id: The gallery entry's id.
        picture: The picture.
        workflow_id: The workflow that saved it, if it is still there.
        created_at: When it was saved.
    """

    id: str
    picture: Picture
    workflow_id: str | None
    created_at: datetime.datetime


class Painter(pydantic.BaseModel):
    """What the Lab's image model can do: the settings worth showing.

    A setting without a range or a list is fixed for this model. This
    mirrors the catalog's `image` features, as Images' painter does.

    Attributes:
        model: Its catalog id; none for a Bloom worker's model.
        model_name: Its name.
        variant: The catalog id of its variant, or `<provider>:<variant>`
            for a Bloom worker's.
        provider: The Bloom worker that draws it, by name; None on this
            machine.
        size: The side of its native square, in pixels.
        steps: Its default steps; `max_steps` the most.
        cfg_scale: Its default CFG scale; `max_cfg_scale` the most.
        guidance: Its default guidance, if it takes one; `max_guidance`
            the most.
        negative_prompt: Whether a negative prompt does something.
        samplers: Sampling methods to choose from; `sampler` the default.
        schedulers: Sigma schedulers to choose from; `scheduler` the
            default.
        init_image: Whether it starts from a picture; `strength` how far
            it moves from it by default.
        ref_images: How many reference pictures it takes; 0 for none.
    """

    model: str | None
    model_name: str | None
    variant: str
    provider: str | None = None
    size: int
    steps: int
    max_steps: int | None = None
    cfg_scale: float = 1.0
    max_cfg_scale: float | None = None
    guidance: float | None = None
    max_guidance: float | None = None
    negative_prompt: bool = False
    samplers: list[str] = []
    sampler: str | None = None
    schedulers: list[str] = []
    scheduler: str | None = None
    init_image: bool = False
    strength: float | None = None
    ref_images: int = 0


class Lora(pydantic.BaseModel):
    """A LoRA in the library that the Lab's image model can draw with.

    Attributes:
        id: Its id, which a Load LoRA's `lora_name` holds.
        name: Its name for people.
        trained_words: Words that call it up in a prompt.
        covers: The parts of the model it changes: `model`,
            `text_encoder`.
    """

    id: str
    name: str
    trained_words: list[str]
    covers: list[str]


class Loras(pydantic.BaseModel):
    """The LoRAs the Lab's image model can take.

    Attributes:
        family: The model's family, or null when nothing serves the
            painter or its model belongs to none.
        family_name: The family's name for people.
        supported: Whether Bloom applies LoRAs to that family.
        why_not: Why not, in words, when it does not.
        loras: The library's LoRAs for that family, newest first.
    """

    family: str | None
    family_name: str | None
    supported: bool
    why_not: str | None
    loras: list[Lora]


def _now() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat()


def _changed_elsewhere() -> bloom_sdk.ProblemError:
    return bloom_sdk.ProblemError(
        http.HTTPStatus.CONFLICT,
        "workflow_changed",
        "This workflow was changed elsewhere, in another tab or on the list "
        "of workflows. Load the newer one, then make your change again.",
    )


def _not_found(what: str) -> bloom_sdk.ProblemError:
    return bloom_sdk.ProblemError(
        http.HTTPStatus.NOT_FOUND,
        f"{what}_not_found",
        f"This {what} does not exist. It may have been deleted.",
    )


_RUN_COLUMNS = (
    "id, workflow_id, target, state, created_at, ended_at, "
    "(SELECT coalesce(max(seq), 0) FROM run_events WHERE run_id = runs.id) "
    "AS last_seq"
)


async def _last_run(workflow_id: str) -> Run | None:
    row = await app.db.fetchone(
        f"SELECT {_RUN_COLUMNS} FROM runs WHERE workflow_id = ? "
        "ORDER BY created_at DESC LIMIT 1",
        (workflow_id,),
    )
    return None if row is None else Run.model_validate(row)


async def _owned(workflow_id: str, user: bloom_sdk.User) -> Workflow:
    """The workflow in the path, if it is the user's."""
    row = await app.db.fetchone(
        "SELECT id, revision, document, created_at, updated_at "
        "FROM workflows WHERE id = ? AND user_id = ?",
        (workflow_id, user.id),
    )
    if row is None:
        raise _not_found("workflow")
    saved = workflow.migrate(
        workflow.WorkflowIn.model_validate_json(row["document"])
    )
    return Workflow(
        **saved.model_dump(),
        id=row["id"],
        revision=row["revision"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        last_run=await _last_run(row["id"]),
    )


Owned = Annotated[Workflow, fastapi.Depends(_owned)]


async def _owned_run(run_id: str, user: bloom_sdk.User) -> Run:
    """The run in the path, if it is the user's."""
    row = await app.db.fetchone(
        f"SELECT {_RUN_COLUMNS} FROM runs WHERE id = ? AND user_id = ?",
        (run_id, user.id),
    )
    if row is None:
        raise _not_found("run")
    return Run.model_validate(row)


OwnedRun = Annotated[Run, fastapi.Depends(_owned_run)]


def _checked(body: workflow.WorkflowIn) -> str:
    """The workflow as saved, if its shape is right.

    Nodes made with an older version of their type are brought up to date.
    """
    body = workflow.migrate(body)
    problems = workflow.validate(body, complete=False)
    if problems:
        raise _InvalidError(problems, running=False)
    return body.model_dump_json()


async def _changed(user_id: str) -> None:
    """Tells the user's dashboards their workflows changed, if it can."""
    try:
        await app.items.changed(user_id)
    except Exception:
        _logger.warning(
            "Could not tell %s's dashboards", user_id, exc_info=True
        )


@app.get("/node-types")
async def list_node_types() -> list[workflow.NodeType]:
    """Lists every node a workflow may have, with its inputs and outputs."""
    return workflow.NODE_TYPES


@app.get("/painter")
async def get_painter() -> Painter | None:
    """Says what the Lab's image model can do; null when none serves it."""
    found = await app.models.image("painter")
    return None if found is None else Painter.model_validate(found)


@app.get("/loras")
async def list_loras() -> Loras:
    """Lists the library's LoRAs the Lab's image model can draw with.

    An admin adds them in Models › Find; a Load LoRA offers these by name.
    """
    return Loras.model_validate(await app.models.loras("painter"))


@app.get("/starters")
async def list_starters() -> list[starters.Starter]:
    """Lists workflows to start from, to save as one's own."""
    return starters.STARTERS


@app.get("/workflows")
async def list_workflows(user: bloom_sdk.User) -> list[WorkflowSummary]:
    """Lists the user's workflows, the most recently saved first."""
    rows = await app.db.fetchall(
        "SELECT w.id, w.name, w.updated_at, (SELECT state FROM runs r "
        "WHERE r.workflow_id = w.id ORDER BY r.created_at DESC LIMIT 1) "
        "AS state FROM workflows w WHERE w.user_id = ? "
        "ORDER BY w.updated_at DESC",
        (user.id,),
    )
    return [WorkflowSummary.model_validate(row) for row in rows]


@app.post("/workflows", status_code=http.HTTPStatus.CREATED, responses=_INVALID)
async def create_workflow(
    body: workflow.WorkflowIn, user: bloom_sdk.User
) -> Workflow:
    """Saves a new workflow.

    Its shape is checked (`invalid_workflow`); inputs may still be
    missing, as in any workflow being built.
    """
    document = _checked(body)
    workflow_id = uuid.uuid4().hex
    now = _now()
    await app.db.execute(
        "INSERT INTO workflows (id, user_id, name, document, created_at, "
        "updated_at) VALUES (?, ?, ?, ?, ?, ?)",
        (workflow_id, user.id, body.name, document, now, now),
    )
    await _changed(user.id)
    return await _owned(workflow_id, user)


@app.get("/workflows/{workflow_id}")
async def get_workflow(found: Owned) -> Workflow:
    """Returns a workflow, with its latest run."""
    return found


@app.put("/workflows/{workflow_id}", responses=_INVALID)
async def update_workflow(
    found: Owned, body: WorkflowUpdate, user: bloom_sdk.User
) -> Workflow:
    """Saves a workflow as given, whole, as its next revision.

    Its shape is checked (`invalid_workflow`). It must be made from the
    revision saved: one saved meanwhile, by another tab or a rename,
    refuses it (`workflow_changed`) rather than be overwritten unseen.
    """
    document = _checked(workflow.WorkflowIn(name=body.name, nodes=body.nodes))
    saved = await app.db.execute(
        "UPDATE workflows SET name = ?, document = ?, updated_at = ?, "
        "revision = revision + 1 WHERE id = ? AND revision = ?",
        (body.name, document, _now(), found.id, body.revision),
    )
    if not saved:
        raise _changed_elsewhere()
    if body.name != found.name:
        await _changed(user.id)
    return await _owned(found.id, user)


@app.post(
    "/workflows/{workflow_id}/duplicate", status_code=http.HTTPStatus.CREATED
)
async def duplicate_workflow(found: Owned, user: bloom_sdk.User) -> Workflow:
    """Saves a copy of a workflow, without its runs."""
    copy = workflow.WorkflowIn(
        name=f"{found.name} (copy)"[:200], nodes=found.nodes
    )
    return await create_workflow(copy, user)


@app.delete("/workflows/{workflow_id}", status_code=http.HTTPStatus.NO_CONTENT)
async def delete_workflow(found: Owned, user: bloom_sdk.User) -> None:
    """Deletes a workflow and its runs, stopping one that works.

    Pictures it saved to the gallery stay there.
    """
    for run in [*_runs.values()]:
        if run.workflow_id == found.id and run.task is not None:
            run.task.cancel()
            await asyncio.wait({run.task})
    await app.db.execute("DELETE FROM workflows WHERE id = ?", (found.id,))
    await _changed(user.id)


@app.post(
    "/workflows/{workflow_id}/runs",
    status_code=http.HTTPStatus.ACCEPTED,
    responses=_INVALID,
)
async def start_run(found: Owned, body: RunIn, user: bloom_sdk.User) -> Run:
    """Runs a workflow as saved, whole or up to one node.

    It runs in the background: follow it with `stream_run_events`. It
    runs the revision named, if it is still the one saved
    (`workflow_changed`). Every input it needs must be set
    (`invalid_workflow`), and it may ask the models at most 16 times
    (`too_large`). One run works per person; up to three more wait
    (`too_many_waiting`).
    """
    if body.revision != found.revision:
        raise _changed_elsewhere()
    document = workflow.WorkflowIn(name=found.name, nodes=found.nodes)
    if body.to is not None and body.to not in document.nodes:
        raise bloom_sdk.ProblemError(
            http.HTTPStatus.NOT_FOUND,
            "node_not_found",
            f"This workflow has no node “{body.to}”. Save it, then try again.",
        )
    shown = set(workflow.order(document, body.to))
    problems = [
        problem
        for problem in workflow.validate(document, complete=True)
        if problem.node in shown or problem.code == "too_large"
    ]
    if problems:
        raise _InvalidError(problems, running=True)
    # A run up to a Reroute runs up to what feeds it.
    to = body.to and workflow.through(document, body.to)
    if to is not None and workflow.TYPES[document.nodes[to].type].folded:
        raise bloom_sdk.ProblemError(
            http.HTTPStatus.UNPROCESSABLE_CONTENT,
            "not_runnable",
            "This node runs inside the VAE Decode it feeds. Run to that "
            "node instead.",
        )
    asked = sum(
        1 for node_id in shown if workflow.TYPES[found.nodes[node_id].type].slot
    )
    if asked > workflow.MAX_MODEL_NODES:
        raise bloom_sdk.ProblemError(
            http.HTTPStatus.UNPROCESSABLE_CONTENT,
            "too_large",
            f"A run may ask the models at most {workflow.MAX_MODEL_NODES} "
            f"times, and this one would ask them {asked} times. Run part of "
            "it with Run to here, or split it in two.",
        )
    waiting = sum(
        1
        for run in _runs.values()
        if run.user_id == user.id and not run.started
    )
    if waiting >= _WAITING_PER_USER:
        raise bloom_sdk.ProblemError(
            http.HTTPStatus.TOO_MANY_REQUESTS,
            "too_many_waiting",
            "Runs of yours are already waiting. Let one finish or cancel "
            "it, then try again.",
        )
    run_id = uuid.uuid4().hex
    await app.db.execute(
        "INSERT INTO runs (id, user_id, workflow_id, target, state, "
        "document, created_at) VALUES (?, ?, ?, ?, 'queued', ?, ?)",
        (
            run_id,
            user.id,
            found.id,
            body.to,
            document.model_dump_json(),
            _now(),
        ),
    )
    log = await _new_log(run_id)
    await log.append(runlog.RunEvent(state="queued"))
    run = _Run(run_id, user.id, found.id, document, body.to, log)
    _runs[run_id] = run
    run.task = asyncio.create_task(_work(run))
    return await _owned_run(run_id, user)


@app.get("/runs/{run_id}")
async def get_run(run: OwnedRun) -> Run:
    """Returns a run and where it is."""
    return run


@app.get("/runs/{run_id}/events", response_class=sse.EventSourceResponse)
async def stream_run_events(
    run: OwnedRun,
    after: Annotated[int | None, fastapi.Query(ge=0)] = None,
    last_event_id: Annotated[
        str | None, fastapi.Header(alias="Last-Event-ID")
    ] = None,
) -> AsyncIterator[runlog.Entry]:
    """Streams a run's events, as server-sent events.

    First those after `after` (or the `Last-Event-ID` header; all without
    either), then the latest progress of each node at work (`live`, with
    no id), then each event as it happens. The stream ends once the run
    has ended; a client that loses it resumes after its last saved event.
    """
    if after is None:
        after = int(last_event_id) if (last_event_id or "").isdigit() else 0
    # Joined before the replay, so nothing said meanwhile is missed. A run
    # without a log has ended, or ends as this reads.
    log = _logs.get(run.id)
    reader = None if log is None else log.reader()
    try:
        last, ended = after, run.state in runlog.ENDED
        for entry in await runlog.entries(app.db, run.id, after):
            last = entry.seq
            ended = ended or (
                isinstance(entry.event, runlog.RunEvent)
                and entry.event.state in runlog.ENDED
            )
            yield _sent(entry)
        if log is None or reader is None or ended or log.ended:
            return
        told = [*log.progress.values()]
        for entry in told:
            yield _sent(entry)
        while (entry := await reader.get()) is not None:
            # Progress told before this reader joined may be queued too.
            if any(entry is each for each in told):
                continue
            if entry.live or entry.seq > last:
                last = max(last, entry.seq)
                yield _sent(entry)
    finally:
        if log is not None and reader is not None:
            log.readers.discard(reader)


def _sent(entry: runlog.Entry) -> sse.ServerSentEvent:
    return sse.ServerSentEvent(
        data=runlog.sent(entry), id=None if entry.live else str(entry.seq)
    )


@app.get("/runs/{run_id}/nodes/{node_id}/outputs/{output}/text")
async def get_output_text(run: OwnedRun, node_id: str, output: str) -> MadeText:
    """Returns the whole text a node made in a run.

    The stream carries a text's first 10,000 characters; this is all of
    it, for the page to show and copy.
    """
    text = await runlog.made_text(app.db, run.id, node_id, output)
    if text is None:
        raise bloom_sdk.ProblemError(
            http.HTTPStatus.NOT_FOUND,
            "output_not_found",
            f"“{node_id}” made no text called “{output}” in this run. "
            "Run it again to make one.",
        )
    return MadeText(text=text)


@app.post("/runs/{run_id}/cancel")
async def cancel_run(run: OwnedRun, user: bloom_sdk.User) -> Run:
    """Cancels a run that waits or works; one that ended stays as it is."""
    working = _runs.get(run.id)
    if working is not None and working.task is not None:
        working.task.cancel()
        await asyncio.wait({working.task})
    return await _owned_run(run.id, user)


@app.post("/pictures", status_code=http.HTTPStatus.CREATED)
async def upload_picture(body: PictureIn, user: bloom_sdk.User) -> Picture:
    """Keeps a picture of the user's, as PNG, for a Picture node.

    It is kept at most 2048 pixels on a side, once however often it is
    given; a picture over 40 megapixels is refused before it is decoded
    (`invalid_image`). It is forgotten a day after no workflow, run or
    gallery of the user's names it.
    """
    async with _uploads:
        picture = await asyncio.to_thread(media.decode_upload, body.data)
        kept = await asyncio.to_thread(media.keep, app.data_dir, picture)
    await media.hold(app.db, user.id, kept)
    return Picture(id=kept.id, width=kept.width, height=kept.height)


async def _held(picture_id: str, user: bloom_sdk.User) -> media.Kept:
    kept = await media.held(app.db, user.id, picture_id)
    if kept is None:
        raise bloom_sdk.ProblemError(
            http.HTTPStatus.NOT_FOUND,
            "picture_not_found",
            "This picture is not one of yours, or no longer kept.",
        )
    return kept


Held = Annotated[media.Kept, fastapi.Depends(_held)]


@app.get(
    "/pictures/{picture_id}",
    response_class=fastapi.responses.FileResponse,
    responses={http.HTTPStatus.OK: {"content": {"image/png": {}}}},
)
async def get_picture(picture: Held) -> fastapi.responses.FileResponse:
    """Returns a picture of the user's, as PNG."""
    return fastapi.responses.FileResponse(
        media.directory(app.data_dir) / f"{picture.id}.png",
        media_type="image/png",
        filename=f"lab-{picture.id[:12]}.png",
        content_disposition_type="inline",
    )


@app.get(
    "/pictures/{picture_id}/thumbnail",
    response_class=fastapi.responses.FileResponse,
    responses={http.HTTPStatus.OK: {"content": {"image/webp": {}}}},
)
async def get_picture_thumbnail(
    picture: Held,
) -> fastapi.responses.FileResponse:
    """Returns a picture at most 512 pixels on a side, as WebP."""
    return fastapi.responses.FileResponse(
        media.directory(app.data_dir) / f"{picture.id}.webp",
        media_type="image/webp",
    )


@app.get("/gallery")
async def list_gallery(user: bloom_sdk.User) -> list[GalleryPicture]:
    """Lists the pictures the user saved, the newest first."""
    rows = await app.db.fetchall(
        "SELECT g.id, g.workflow_id, g.created_at, p.id AS picture_id, "
        "p.width, p.height FROM gallery g JOIN pictures p "
        "ON p.user_id = g.user_id AND p.id = g.picture_id "
        "WHERE g.user_id = ? ORDER BY g.created_at DESC",
        (user.id,),
    )
    return [
        GalleryPicture(
            id=row["id"],
            workflow_id=row["workflow_id"],
            created_at=row["created_at"],
            picture=Picture(
                id=row["picture_id"], width=row["width"], height=row["height"]
            ),
        )
        for row in rows
    ]


@app.delete("/gallery/{entry_id}", status_code=http.HTTPStatus.NO_CONTENT)
async def delete_gallery_picture(entry_id: str, user: bloom_sdk.User) -> None:
    """Takes a picture out of the user's gallery."""
    deleted = await app.db.execute(
        "DELETE FROM gallery WHERE id = ? AND user_id = ?", (entry_id, user.id)
    )
    if not deleted:
        raise _not_found("picture")


@app.items.list
async def list_workflow_items(
    user: bloom_sdk.UserInfo, q: str, limit: int, cursor: str | None
) -> items.Page:
    """Lists the user's workflows whose name has every word of `q`."""
    words = q.split()
    offset = int(cursor) if cursor and cursor.isdigit() else 0
    rows = await app.db.fetchall(
        "SELECT w.id, w.name, w.updated_at, (SELECT state FROM runs r "
        "WHERE r.workflow_id = w.id ORDER BY r.created_at DESC LIMIT 1) "
        "AS state FROM workflows w WHERE w.user_id = ?"
        + " AND w.name LIKE ? ESCAPE '\\'" * len(words)
        + " ORDER BY w.updated_at DESC, w.id LIMIT ? OFFSET ?",
        (
            user.id,
            *(f"%{_escape(word)}%" for word in words),
            limit + 1,
            offset,
        ),
    )
    states: dict[Any, items.State] = {
        "queued": "working",
        "running": "working",
        "failed": "failed",
    }
    return items.Page(
        items=[
            items.Item(
                id=row["id"],
                title=row["name"],
                path=f"/w/{row['id']}",
                updated_at=row["updated_at"],
                state=states.get(row["state"]),
            )
            for row in rows[:limit]
        ],
        next_cursor=str(offset + limit) if len(rows) > limit else None,
    )


def _escape(word: str) -> str:
    return word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@app.items.rename
async def rename_workflow_item(
    user: bloom_sdk.UserInfo, item_id: str, title: str
) -> None:
    """Renames one of the user's workflows, as its next revision."""
    found = await _owned(item_id, user)
    renamed = workflow.WorkflowIn(name=title, nodes=found.nodes)
    await app.db.execute(
        "UPDATE workflows SET name = ?, document = ?, updated_at = ?, "
        "revision = revision + 1 WHERE id = ?",
        (renamed.name, renamed.model_dump_json(), _now(), found.id),
    )


@app.items.delete
async def delete_workflow_item(user: bloom_sdk.UserInfo, item_id: str) -> None:
    """Deletes one of the user's workflows and its runs."""
    found = await _owned(item_id, user)
    for run in [*_runs.values()]:
        if run.workflow_id == found.id and run.task is not None:
            run.task.cancel()
            await asyncio.wait({run.task})
    await app.db.execute("DELETE FROM workflows WHERE id = ?", (found.id,))


# The logs of runs that have not ended: made when a run starts, or at
# startup to end the runs left; gone once the run ends.
_logs: dict[str, runlog.Log] = {}


async def _new_log(run_id: str) -> runlog.Log:
    """The log of a run that has not ended, for all that write or read it."""
    row = await app.db.fetchone(
        "SELECT coalesce(max(seq), 0) AS seq FROM run_events WHERE run_id = ?",
        (run_id,),
    )
    assert row is not None
    log = _logs[run_id] = runlog.Log(app.db, run_id, row["seq"])
    return log


async def _end(
    log: runlog.Log,
    user_id: str,
    state: runlog.RunState,
    error: runlog.Failure | None = None,
) -> None:
    await app.db.execute(
        "UPDATE runs SET state = ?, ended_at = ? WHERE id = ?",
        (state, _now(), log.run_id),
    )
    await log.append(runlog.RunEvent(state=state, error=error))
    _logs.pop(log.run_id, None)
    await _changed(user_id)


async def _work(run: _Run) -> None:
    """Runs a run once its person's earlier run has ended."""
    state: runlog.RunState = "failed"
    error = None
    try:
        async with _turns.setdefault(run.user_id, asyncio.Lock()):
            run.started = True
            await app.db.execute(
                "UPDATE runs SET state = 'running' WHERE id = ?", (run.id,)
            )
            await run.log.append(runlog.RunEvent(state="running"))
            await _changed(run.user_id)
            async with app.busy():
                whole = await executor.execute(app, run)
            state = "done" if whole else "failed"
    except asyncio.CancelledError:
        state = run.stop_reason
    except Exception:
        _logger.exception("Run %s failed.", run.id)
        error = runlog.Failure(
            code="run_failed",
            detail="The run stopped unexpectedly. Run it again; if it fails "
            "again, an admin can read why in the Lab’s logs.",
        )
    finally:
        _runs.pop(run.id, None)
        turn = _turns.get(run.user_id)
        if not (
            (turn and turn.locked())
            or any(each.user_id == run.user_id for each in _runs.values())
        ):
            _turns.pop(run.user_id, None)
        try:
            if await app.db.fetchone(
                "SELECT 1 FROM runs WHERE id = ?", (run.id,)
            ):
                await _end(run.log, run.user_id, state, error)
            else:
                run.log.close()
                _logs.pop(run.id, None)
            if time.monotonic() - app.state.tidied >= _TIDY_EVERY:
                await _tidy()
        except Exception:
            _logger.exception("Could not settle run %s.", run.id)


async def _tidy() -> None:
    """Forgets results, runs and pictures past their time.

    A day after it was made a result goes, and so does a run that is not
    its workflow's latest; then the pictures nothing names any more.
    Runs call it at most every `_TIDY_EVERY`; `app.state.tidied` says
    when it last did.
    """
    app.state.tidied = time.monotonic()
    since = datetime.datetime.now(datetime.UTC) - executor.KEPT
    await app.db.execute(
        "DELETE FROM results WHERE created_at < ?", (since.isoformat(),)
    )
    await app.db.execute(
        "DELETE FROM runs WHERE ended_at IS NOT NULL AND created_at < ? "
        "AND id != (SELECT id FROM runs latest WHERE latest.workflow_id = "
        "runs.workflow_id ORDER BY latest.created_at DESC LIMIT 1)",
        (since.isoformat(),),
    )
    await media.sweep(
        app.db,
        app.data_dir,
        datetime.datetime.now(datetime.UTC) - _UNUSED_PICTURE,
    )
