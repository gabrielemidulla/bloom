"""The `sdcpp` engine: one stable-diffusion.cpp `sd-server` per image model.

`sd-server` reads its weights on the first job, not when it starts, so a
load ends with a tiny warm-up job: then the weights are in memory, the
scheduler measures them, and a model that cannot run on a device fails
there (and falls back to the next) instead of on the first request.

Generation goes through its native job API rather than its OpenAI one,
because only jobs report progress and can be cancelled.

Each instance gets a private empty directory, its working directory and
home of its DGL scripts and outputs, and a random API key: its DGL routes
cannot be turned off, and they read and write files there, so only the
manager may call it. Automatic downloads (`--autodl`) stay off, its
default. Its LoRA directory holds only the LoRAs of the job it runs,
linked there by library id for the job.
"""

import asyncio
import collections
from collections.abc import AsyncIterator
import contextlib
import dataclasses
import math
import os
import pathlib
import secrets
import shutil
import tempfile
from typing import Any

import httpx

from app import catalog
from app import ledger
from app.engines import process

_POLL = 0.25
# A preview of every step: `proj` projects the latent to RGB, nearly free,
# and a poll reads only the latest.
_PREVIEW = {"preview": "proj", "preview_interval": 1}
# Big enough to load every component, small enough to take a moment.
_WARM_UP = {"prompt": "warm-up", "width": 64, "height": 64, "seed": 0}
_DONE = ("completed", "failed", "cancelled")
# What sd-server holds beyond its `--max-vram`: the budget covers weights
# and the buffers it registers, not the CUDA context (docs/guides/backend.md
# at f036d77). Measured on an RTX 3060 at most 487 MiB over a budget that
# binds when it decodes in tiles (FLUX.2 klein 9B with four reference
# pictures); up to 662 over in one piece, which is why a grant below the
# want decodes in tiles (see `catalog/image.yaml`).
_OUTSIDE_BUDGET_MB = 512
# What a model that takes reference pictures may hold beyond that: klein
# 4B with its encoder in RAM and four went 646 over a budget that binds,
# at a grant of 6,628, so 134 past the grant. At its least for four it
# went 422 over, so up to this above its least it keeps the budget it was
# measured in there; and the budget it gives up keeps as much more of its
# weights in RAM.
_REFERENCES_OUTSIDE_MB = 192
# System RAM an instance on a GPU holds at a full grant, for a model that
# does not declare its measured `ram_mb`: in the catalog, SD3.5 and SDXL
# hold 2,158 to 2,679 MiB resident, larger models and those keeping their
# encoders in RAM more (see `catalog/image.yaml`).
_RAM_MB = 2560
# What its least adds to the RAM it frees on the GPU, for a model that
# does not declare its measured `min_ram_mb`.
_SHORT_RAM_MB = 600
# Where a pass spends its time, as fractions of it: encoding the prompt,
# sampling, then decoding and encoding the picture.
_SAMPLING_STARTS = 0.1
_SAMPLING_ENDS = 0.9
# The components that are text encoders.
_ENCODERS = ("llm", "clip_l", "clip_g", "t5xxl")
# The flag that loads each component: the text encoders' keep their
# underscores (`sd-server --help` at f036d77).
_FLAGS = {
    "model": "--model",
    "diffusion_model": "--diffusion-model",
    "llm": "--llm",
    "clip_l": "--clip_l",
    "clip_g": "--clip_g",
    "t5xxl": "--t5xxl",
    "vae": "--vae",
}


@dataclasses.dataclass(frozen=True)
class Config:
    """How to run one image model.

    Attributes:
        model_dir: Directory with the variant's files.
        files: Path of each component's file, e.g. `diffusion_model`.
        steps: Default sampling steps.
        cfg_scale: Default guidance scale.
        one_piece: Whether the catalog's want was measured decoding in one
            piece (`Memory.one_piece`).
        encoder_in_ram: Whether the text encoders' weights stay in RAM on
            a GPU (`Memory.encoder_in_ram`).
        references: Whether reference pictures need more memory
            (`Memory.ref_first_mb`, `Memory.ref_mb`).
    """

    model_dir: pathlib.Path
    files: dict[str, pathlib.Path]
    steps: int
    cfg_scale: float
    one_piece: bool = False
    encoder_in_ram: bool = False
    references: bool = False


class GenerationError(Exception):
    """`sd-server` could not make the picture; the message says why."""


@dataclasses.dataclass(frozen=True)
class Lora:
    """A LoRA a request applies.

    Attributes:
        name: Its file's name in the instance's LoRA directory: its
            library id and format's suffix, never anything a person typed.
        blob: Its file in the store.
        multiplier: Its strength.
        merged: Whether `sd-server` merges it into the weights rather
            than apply it as the model samples (`lora.Fit.at_runtime`).
    """

    name: str
    blob: pathlib.Path
    multiplier: float
    merged: bool = False


@dataclasses.dataclass(frozen=True)
class Hires:
    """A second pass over the first's latent, in `sd-server`'s terms.

    Attributes:
        width: Width it draws, a multiple of 16.
        height: Height it draws, a multiple of 16.
        steps: Steps it runs.
        strength: `sd-server`'s `denoising_strength`: it runs `steps` of
            a schedule of `int(steps / strength)`; see `hires_strength`.
        upscaler: How the latent is enlarged, `sd-server`'s name.
    """

    width: int
    height: int
    steps: int
    strength: float
    upscaler: str


# The longest schedule of a second pass: `sd-server` makes up to 10000
# steps, and the strength sent asks for half a step more.
HIRES_SCHEDULE = 9_999


def hires_strength(steps: int, schedule: int) -> float:
    """Returns the `denoising_strength` that runs the last `steps` of one.

    `sd-server` makes a schedule of `int(steps / strength)` steps, with
    `strength` read as a 32-bit float, one longer when that is `steps`
    and `strength` is below 1, and runs its last `steps`. A strength
    halfway between two schedule lengths survives the rounding; a schedule
    no longer than `steps` is the whole one, strength 1.

    Args:
        steps: Steps the pass runs.
        schedule: Steps of the schedule they are the last of, up to
            `HIRES_SCHEDULE`.

    Returns:
        The strength to send.
    """
    if schedule <= steps:
        return 1.0
    return steps / (schedule + 0.5)


@dataclasses.dataclass(frozen=True)
class Inputs:
    """What a request sets besides its prompt, size, seed, steps and count.

    None leaves a setting to the model: the defaults `sd-server` was
    started with, or its own for the architecture. Pictures are base64.
    """

    negative_prompt: str | None = None
    cfg_scale: float | None = None
    guidance: float | None = None
    sampler: str | None = None
    scheduler: str | None = None
    init_image: str | None = None
    strength: float | None = None
    mask_image: str | None = None
    ref_images: tuple[str, ...] = ()
    loras: tuple[Lora, ...] = ()
    clip_skip: int | None = None
    flow_shift: float | None = None
    hires: Hires | None = None


def job_body(
    prompt: str,
    width: int,
    height: int,
    seed: int,
    steps: int,
    n: int,
    tiled: bool,
    inputs: Inputs,
    previews: bool = False,
) -> dict[str, Any]:
    """Returns the `img_gen` job for a request, in `sd-server`'s fields."""
    sample: dict[str, Any] = {"sample_steps": steps}
    if inputs.flow_shift is not None:
        sample["flow_shift"] = inputs.flow_shift
    if inputs.sampler is not None:
        sample["sample_method"] = inputs.sampler
    if inputs.scheduler is not None:
        sample["scheduler"] = inputs.scheduler
    guidance = {
        name: value
        for name, value in (
            ("txt_cfg", inputs.cfg_scale),
            ("distilled_guidance", inputs.guidance),
        )
        if value is not None
    }
    if guidance:
        sample["guidance"] = guidance
    body: dict[str, Any] = {
        "prompt": prompt,
        "width": width,
        "height": height,
        "seed": seed,
        "batch_count": n,
        "output_format": "png",
        "sample_params": sample,
        "vae_tiling_params": {"enabled": tiled},
    }
    for name in (
        "negative_prompt",
        "init_image",
        "strength",
        "mask_image",
        "clip_skip",
    ):
        value = getattr(inputs, name)
        if value is not None:
            body[name] = value
    if inputs.ref_images:
        body["ref_images"] = list(inputs.ref_images)
    if inputs.loras:
        # A path inside the instance's `--lora-model-dir`; `sd-server`
        # refuses one outside it.
        body["lora"] = [
            {"path": lora.name, "multiplier": lora.multiplier}
            for lora in inputs.loras
        ]
    if inputs.hires is not None:
        body["hires"] = {
            "enabled": True,
            "upscaler": inputs.hires.upscaler,
            "target_width": inputs.hires.width,
            "target_height": inputs.hires.height,
            "steps": inputs.hires.steps,
            "denoising_strength": inputs.hires.strength,
        }
    if previews:
        body |= _PREVIEW
    return body


def fit_size(size: str, native: int) -> tuple[int, int]:
    """Returns the width and height to generate for a requested `size`.

    `auto` is the model's native square. Any other size keeps its aspect
    but is scaled down to the native area if larger; both sides are
    rounded down to multiples of 16, which every model accepts.

    Args:
        size: `WxH` or `auto`.
        native: Side of the model's native square, in pixels.

    Returns:
        Width and height.
    """
    if size == "auto":
        return native, native
    width, height = (int(side) for side in size.split("x"))
    return _scaled(width, height, native, 1.0)


def fit_hires(
    size: str, hires: str, native: int
) -> tuple[tuple[int, int], tuple[int, int]]:
    """Returns the sizes of a hires fix's two passes.

    The second is fitted as `fit_size` fits a request; the first is
    scaled down by as much, so the passes keep the proportion asked.

    Args:
        size: `WxH` or `auto` of the first pass.
        hires: `WxH` of the second.
        native: Side of the model's native square, in pixels.

    Returns:
        Width and height of the first pass, then of the second.
    """
    width, height = (int(side) for side in hires.split("x"))
    scale = min(1.0, math.sqrt(native * native / (width * height)))
    first = (native, native) if size == "auto" else size.split("x")
    return (
        _scaled(int(first[0]), int(first[1]), native, scale),
        _scaled(width, height, native, scale),
    )


def _scaled(
    width: int, height: int, native: int, scale: float
) -> tuple[int, int]:
    """A size scaled by `scale`, then into the native area, in 16s."""
    scale = min(scale, math.sqrt(native * native / (width * height)))
    return (
        max(16, int(width * scale) // 16 * 16),
        max(16, int(height * scale) // 16 * 16),
    )


def for_references(
    spec: ledger.LoadSpec, memory: catalog.Memory, references: int
) -> ledger.LoadSpec:
    """Returns `spec` with the least a request's reference pictures need.

    The first adds `memory.ref_first_mb` to the least on a GPU and each
    past it `memory.ref_mb`, up to the want; an instance granted less
    restarts for the request (`plan`).
    Measured on CUDA, it is applied to Metal as it is: there a grant and
    RAM are one memory, both reserved in full. What the
    extra grant holds goes to sampling, not to weights: the RAM it keeps
    there is the RAM it keeps at its own least (measured with references).
    """
    extra = (
        memory.ref_first_mb + memory.ref_mb * (references - 1)
        if references
        else 0
    )
    if not extra:
        return spec
    placements = []
    for placement in spec.placements:
        need = placement.need
        if placement.device != "cpu":
            need = dataclasses.replace(
                need, min_mb=min(need.want_mb, need.min_mb + extra)
            )
        placements.append(dataclasses.replace(placement, need=need))
    return dataclasses.replace(
        spec, placements=tuple(placements), plain=spec.plain or spec
    )


# RAM a LoRA applied as the model samples holds beside its file: measured
# at most +196 MiB for a 353 MiB file on klein 4B q4_0, so its file and this
# margin cover it.
RUNTIME_LORA_MB = 64
# RAM merged LoRAs hold beside their files, per MiB of the weights they
# change (`lora.Fit.covered_bytes`): measured on SDXL Lightning fp16, a
# fresh engine, after a second picture with them, 1.375 for Pixel Art XL
# (4,213 MiB changed), 1.0 for a watercolor LoRA (1,823 MiB).
MERGED_RAM = 1.4
# What they take on a GPU past what the model alone samples in, outside the
# engine's budget, per MiB of their files: measured on the same, its peak
# rose by 724 MiB for Pixel Art XL (163 MiB), 40 for the watercolor (12).
MERGED_GPU = 4.5


def for_loras(
    spec: ledger.LoadSpec,
    loras: tuple[Lora, ...],
    file_mb: int,
    beside_mb: int,
) -> ledger.LoadSpec:
    """Returns `spec` with what a request's LoRAs add to its need.

    `sd-server` reads each LoRA's file onto the device that samples. A
    LoRA it applies as it samples (a quantized model, `lora.Fit`) holds
    no more: applied at runtime, measured on FLUX.2 klein 4B q4_0 (a
    353 MiB file: +354 MiB on the GPU, at most +196 MiB of RAM), so RAM
    beside its file is `RUNTIME_LORA_MB`. The want stays the model's:
    the plan grows an instance whose want is the request's
    (`plan._short`).

    One merged into the weights copies every weight it changes, and
    `sd-server` keeps a merged copy for every set of LoRAs and strengths
    it is asked for until it stops (its model cache, at f036d77), so the
    request runs only on an instance that merged that set, or none yet
    (`LoadSpec.merged`). In RAM it holds those weights and more
    (`MERGED_RAM`); on a GPU it samples past its budget (`MERGED_GPU`),
    so its want and least grow by that, which its budget leaves out
    (`budget_mb`).

    Either way the files and what is beside them are RAM held beside the
    grant (`Need.ram_mb`), on any device; on a GPU the least also grows
    by the files, that they fit beside the least it samples in. As with
    reference pictures (`for_references`), the request runs on no slower
    kind of device than the model alone would (`plain`).

    Args:
        spec: What to load.
        loras: The LoRAs it draws with.
        file_mb: Their files, in MiB.
        beside_mb: What they change of the model's weights, for those
            merged into them, or else `RUNTIME_LORA_MB` each, in MiB.
    """
    if not loras:
        return spec
    merged = any(lora.merged for lora in loras)
    ram = file_mb + (math.ceil(beside_mb * MERGED_RAM) if merged else beside_mb)
    past = math.ceil(file_mb * MERGED_GPU) if merged else 0
    placements = []
    for placement in spec.placements:
        need = dataclasses.replace(
            placement.need,
            ram_mb=placement.need.ram_mb + ram,
            min_ram_mb=None
            if placement.need.min_ram_mb is None
            else placement.need.min_ram_mb + ram,
        )
        if placement.device != "cpu":
            want = need.want_mb + past
            need = dataclasses.replace(
                need,
                want_mb=want,
                min_mb=min(want, need.min_mb + max(file_mb, past)),
            )
        placements.append(dataclasses.replace(placement, need=need))
    return dataclasses.replace(
        spec,
        placements=tuple(placements),
        plain=spec.plain or spec,
        merged=tuple((lora.name, lora.multiplier) for lora in loras)
        if merged
        else (),
    )


def budget_mb(spec: ledger.LoadSpec, device: str, grant_mb: int) -> int:
    """Returns the `--max-vram` of an instance granted `grant_mb` on a GPU.

    It keeps weights in RAM rather than exceed its budget, so the grant is
    the budget plus what `sd-server` holds beyond it: for merged LoRAs,
    what they add to the want (`for_loras`).
    """
    budget = grant_mb - _OUTSIDE_BUDGET_MB
    past = 0
    if spec.merged:
        wants = [
            next(p.need.want_mb for p in s.placements if p.device == device)
            for s in (spec, spec.plain)
        ]
        past = wants[0] - wants[1]
        budget -= past
    if spec.config.references:
        # The least the model alone would have, for the same budget.
        least = (
            next(p.need.min_mb for p in spec.placements if p.device == device)
            - past
        )
        budget = max(
            budget - _REFERENCES_OUTSIDE_MB,
            min(budget, least - _OUTSIDE_BUDGET_MB),
        )
    return max(budget, _OUTSIDE_BUDGET_MB)


def tiles(instance: ledger.Instance, inputs: Inputs) -> bool:
    """Whether a request's pictures decode in tiles.

    In one piece only granted all it wants, and only where that want was
    measured decoding in one piece: such a decode is not bound by
    `--max-vram`, and one that cannot allocate crashes `sd-server` rather
    than fall back to tiles. A picture to start from, and its mask, add
    little to its peak (FLUX.2 klein 4B: 66 MiB, see `catalog/image.yaml`);
    reference pictures add their own tokens to sampling, and always decode
    in tiles.
    """
    config: Config = instance.spec.config
    return not config.one_piece or instance.short or bool(inputs.ref_images)


def _progress(
    job: dict[str, Any], images: int, passes: int = 1
) -> tuple[float, str]:
    """Returns how far a job is, from 0 to 1, and its current stage.

    `sd-server`'s `pass` counts sampling passes through the whole job from
    1: picture *i*'s pass *p* of `passes` is `i * passes + p`.
    """
    progress = job.get("progress") or {}
    stage = progress.get("stage") or job.get("status", "")
    done = max(0, (progress.get("pass") or 1) - 1)
    if stage == "sampling" and progress.get("total"):
        part = progress.get("completed", 0) / progress["total"]
        within = _SAMPLING_STARTS + part * (_SAMPLING_ENDS - _SAMPLING_STARTS)
    elif stage in ("vae_decode", "encoding"):
        within = _SAMPLING_ENDS
    else:
        within = 0.0
    return min(1.0, (done + within) / (images * passes)), stage


def _preview(sent: object, passes: int) -> dict[str, Any] | None:
    """A preview a poll of `sd-server` saw, in Bloom's terms.

    Args:
        sent: The job's `preview`: `{"pass", "step", "total_steps",
            "b64_json"}`, its `pass` counted as `_progress` reads it.
        passes: Sampling passes of each picture: 2 with a hires fix.

    Returns:
        `{"index", "pass", "step", "total_steps", "b64_json"}`: the
        picture's index from 0 and its pass from 1. None for anything
        else, which is dropped rather than ending the job.
    """
    if not isinstance(sent, dict):
        return None
    data = sent.get("b64_json")
    counts = [sent.get(name) for name in ("pass", "step", "total_steps")]
    if not isinstance(data, str) or not data:
        return None
    # A bool is an int too, and no count.
    if not all(type(count) is int and count >= 1 for count in counts):
        return None
    number, step, total = counts
    if step > total:
        return None
    return {
        "index": (number - 1) // passes,
        "pass": (number - 1) % passes + 1,
        "step": step,
        "total_steps": total,
        "b64_json": data,
    }


class SdCpp:
    """Runs `sd-server`.

    Args:
        binary: Path or name of `sd-server`.
        ports: Port allocator.
        log_dir: Where each instance's log goes.
        client: HTTP client for warm-ups and jobs.
        lora_root: Where each instance's LoRA directory goes: on the blob
            store's file system, since a job's LoRAs are hard links to
            their blobs (`sd-server` skips a symbolic link that leads out
            of its directory).
    """

    def __init__(
        self,
        binary: str,
        ports: process.Ports,
        log_dir: pathlib.Path,
        client: httpx.AsyncClient,
        lora_root: pathlib.Path,
    ) -> None:
        # Absolute, since each instance runs in a directory of its own.
        self._binary = os.path.abspath(binary) if os.sep in binary else binary
        self._ports = ports
        self._log_dir = log_dir
        self._client = client
        self._lora_root = lora_root
        self._warm_ups: dict[int, str] = {}
        self._directories: dict[int, pathlib.Path] = {}
        self._lora_dirs: dict[int, pathlib.Path] = {}
        # Jobs drawing with each link: one job's end must not take a LoRA
        # from another still drawing with it.
        self._linked: collections.Counter[pathlib.Path] = collections.Counter()

    def need(
        self,
        variant: catalog.Variant,
        kind: str,
        context: int,
        learned_mb: int | None = None,
    ) -> ledger.Need:
        """Returns the catalog's need; image models have no context.

        On a GPU it runs in as little as the catalog's `min_mb`: it keeps
        in RAM the weights its budget leaves out, and decodes in tiles. Its
        RAM is the catalog's measured `ram_mb` and `min_ram_mb` where given.
        """
        del context, learned_mb  # No context; it never learns.
        memory = variant.memory
        want = memory.estimate_mb(0)
        if kind == "cpu":
            if memory.encoder_in_ram:
                # `weights_mb` leaves out the encoders a GPU keeps in RAM;
                # on the CPU they are held with the rest.
                encoders = sum(
                    file.bytes
                    for file in variant.source.files
                    if file.component in _ENCODERS
                )
                want += math.ceil(encoders / 2**20)
            return ledger.Need(want, want)
        least = min(memory.min_mb or want, want)
        ram = memory.ram_mb or _RAM_MB
        min_ram = memory.min_ram_mb or max(ram, _SHORT_RAM_MB + want - least)
        if memory.ref_first_mb or memory.ref_mb:
            # Its budget is that much less at every grant past a little
            # above its least, its want included (`budget_mb`).
            ram += _REFERENCES_OUTSIDE_MB
            min_ram += _REFERENCES_OUTSIDE_MB
        return ledger.Need(want, least, ram, min_ram)

    def learns(self, instance: ledger.Instance) -> bool:
        """False: sd-server draws its buffers per picture, after its load."""
        del instance  # No instance.
        return False

    async def spawn(
        self, spec: ledger.LoadSpec, device: str, grant_mb: int
    ) -> process.ProcessHandle:
        """Starts `sd-server` for `spec` on `device` within `grant_mb`."""
        config: Config = spec.config
        directory = pathlib.Path(tempfile.mkdtemp(prefix="sd-server-"))
        self._lora_root.mkdir(parents=True, exist_ok=True)
        loras = pathlib.Path(
            tempfile.mkdtemp(prefix=f"{spec.key}-", dir=self._lora_root)
        )
        port = self._ports.take()
        key = secrets.token_urlsafe(32)
        key_file = directory / "api-key"
        key_file.write_text(key + "\n")
        command = [
            self._binary,
            "--listen-ip",
            "127.0.0.1",
            "--listen-port",
            str(port),
            # A file keeps the key out of `ps`.
            "--api-key-file",
            str(key_file),
            "--dgl-dir",
            str(directory / "dgl"),
            "--output-dir",
            str(directory / "output"),
            # Its catalog of models to switch to: only this variant's.
            "--model-dir",
            str(config.model_dir.absolute()),
            # Only the LoRAs of the job it runs, linked there for it.
            "--lora-model-dir",
            str(loras.absolute()),
            "--no-media-view",
            "--steps",
            str(config.steps),
            "--cfg-scale",
            str(config.cfg_scale),
        ]
        for component, path in sorted(config.files.items()):
            command += [_FLAGS[component], str(path.absolute())]
        if device == "cpu":
            command += ["--backend", "cpu"]
        else:
            if config.encoder_in_ram:
                # They run once per prompt: copied in for it, at no
                # measured cost, they leave the GPU to the diffusion model.
                command += ["--params-backend", "te=cpu"]
            budget = budget_mb(spec, device, grant_mb)
            command += ["--max-vram", f"{budget / 1024:.2f}"]
        # It needs none of our settings, and has no business with our secrets.
        env = {
            name: value
            for name, value in process.device_env(device).items()
            if not name.startswith("BLOOM_")
        }
        # Its own ggml libraries, before any other on the path (the image's
        # llama.cpp ones are another build).
        libraries = str(pathlib.Path(self._binary).parent)
        env["LD_LIBRARY_PATH"] = os.pathsep.join(
            filter(None, [libraries, env.get("LD_LIBRARY_PATH")])
        )
        try:
            handle = await process.start(
                command,
                port=port,
                device=device,
                log_path=self._log_dir / f"{spec.key}.log",
                env=env,
                cwd=directory,
                headers={"Authorization": f"Bearer {key}"},
            )
        except OSError as error:
            self._ports.give_back(port)
            shutil.rmtree(directory, ignore_errors=True)
            shutil.rmtree(loras, ignore_errors=True)
            raise RuntimeError(
                f"cannot run {self._binary!r} ({error.strerror}); install "
                "stable-diffusion.cpp or set BLOOM_MODELS_SD_SERVER"
            ) from error
        self._directories[handle.process.pid] = directory
        self._lora_dirs[handle.process.pid] = loras
        return handle

    async def health(self, handle: process.ProcessHandle) -> bool:
        """Returns whether the server answers and its warm-up is done.

        Raises:
            RuntimeError: The process exited, or the warm-up failed (the
                model cannot run there).
        """
        if not await process.health(handle, "/sdcpp/v1/capabilities"):
            return False
        pid = handle.process.pid
        job_id = self._warm_ups.get(pid)
        if job_id is None:
            job = await self._submit(handle, _WARM_UP | {"batch_count": 1})
            self._warm_ups[pid] = job["id"]
            return False
        job = await self._job(handle, job_id)
        if job["status"] not in _DONE:
            return False
        del self._warm_ups[pid]
        if job["status"] != "completed":
            raise RuntimeError(
                f"the model failed to run: {_error(job)}; "
                f"{process.tail(handle.log_path)}"
            )
        return True

    async def stop(self, handle: process.ProcessHandle, keep: bool) -> None:
        """Stops the server, frees its port and removes its directory."""
        del keep  # It keeps nothing between loads.
        self._warm_ups.pop(handle.process.pid, None)
        await process.stop(handle)
        self._ports.give_back(process.port_of(handle))
        for directories in (self._directories, self._lora_dirs):
            directory = directories.pop(handle.process.pid, None)
            if directory is not None:
                shutil.rmtree(directory, ignore_errors=True)

    async def generate(
        self,
        handle: process.ProcessHandle,
        *,
        prompt: str,
        width: int,
        height: int,
        seed: int,
        steps: int,
        n: int,
        tiled: bool,
        inputs: Inputs = Inputs(),
        previews: bool = False,
    ) -> AsyncIterator[dict[str, Any]]:
        """Generates pictures, reporting progress on the way.

        Image *i* uses `seed + i`. If the caller stops iterating, the job
        is cancelled. Decoding in tiles takes longer and may leave faint
        seams, but needs much less memory: decoding in one piece is not
        bound by `--max-vram` (2.3 GB more at 1024² for FLUX.2 klein);
        `tiles()` says which an instance does.

        Yields:
            `{"progress": <0 to 1>, "stage": ...}` while it works, with
            `previews` also `{"preview": {"index", "pass", "step",
            "total_steps", "b64_json"}}` for each step a poll sees (a
            base64 PNG of the latent; the picture's index from 0, and its
            sampling pass from 1, 2 a hires fix's second), then
            `{"images": [<base64 PNG>, ...]}`.

        Raises:
            GenerationError: The job failed.
            httpx.HTTPError: The server did not answer.
        """
        links = self._link(handle, inputs.loras)
        try:
            job = await self._submit(
                handle,
                job_body(
                    prompt,
                    width,
                    height,
                    seed,
                    steps,
                    n,
                    tiled,
                    inputs,
                    previews,
                ),
            )
        except BaseException:
            self._release(links)
            raise
        finished = False
        passes = 1 if inputs.hires is None else 2
        try:
            last = None
            seen = None
            while True:
                job = await self._job(handle, job["id"])
                if job["status"] in _DONE:
                    finished = True
                    break
                now = _progress(job, n, passes)
                if now != last:
                    last = now
                    yield {"progress": now[0], "stage": now[1]}
                preview = (
                    _preview(job.get("preview"), passes) if previews else None
                )
                if preview is not None:
                    # It keeps only the latest, so a poll may see it again.
                    step = (preview["index"], preview["pass"], preview["step"])
                    if step != seen:
                        seen = step
                        yield {"preview": preview}
                await asyncio.sleep(_POLL)
        finally:
            if not finished:
                with contextlib.suppress(httpx.HTTPError):
                    await asyncio.shield(self._cancel(handle, job["id"]))
            # A LoRA linked here is in use (`library.Library.in_use`).
            self._release(links)
        if job["status"] != "completed":
            raise GenerationError(_error(job))
        images = sorted(job["result"]["images"], key=lambda i: i["index"])
        yield {"images": [image["b64_json"] for image in images]}

    def _link(
        self, handle: process.ProcessHandle, loras: tuple[Lora, ...]
    ) -> list[pathlib.Path]:
        """Links a job's LoRAs into its instance's LoRA directory."""
        links: list[pathlib.Path] = []
        if not loras:
            return links
        directory = self._lora_dirs[handle.process.pid]
        for lora in loras:
            link = directory / lora.name
            if not self._linked[link]:
                try:
                    os.link(lora.blob, link)
                except FileExistsError:
                    pass
                except OSError:
                    self._release(links)
                    raise
            self._linked[link] += 1
            links.append(link)
        return links

    def _release(self, links: list[pathlib.Path]) -> None:
        """Ends a job's use of its links; the last user's end removes one."""
        for link in links:
            self._linked[link] -= 1
            if self._linked[link] <= 0:
                del self._linked[link]
                link.unlink(missing_ok=True)

    async def _submit(
        self, handle: process.ProcessHandle, body: dict[str, Any]
    ) -> dict[str, Any]:
        reply = await self._client.post(
            f"{_root(handle)}/sdcpp/v1/img_gen",
            json=body,
            headers=handle.headers,
            timeout=30,
        )
        if reply.is_error:
            raise GenerationError(_error(_json(reply)))
        return reply.json()

    async def _job(
        self, handle: process.ProcessHandle, job_id: str
    ) -> dict[str, Any]:
        reply = await self._client.get(
            f"{_root(handle)}/sdcpp/v1/jobs/{job_id}",
            headers=handle.headers,
            timeout=30,
        )
        reply.raise_for_status()
        return reply.json()

    async def _cancel(self, handle: process.ProcessHandle, job_id: str) -> None:
        await self._client.post(
            f"{_root(handle)}/sdcpp/v1/jobs/{job_id}/cancel",
            headers=handle.headers,
            timeout=5,
        )


def _root(handle: process.ProcessHandle) -> str:
    return handle.base_url.removesuffix("/v1")


def _json(reply: httpx.Response) -> dict[str, Any]:
    try:
        body = reply.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        return {"error": {"message": f"{reply.status_code} {reply.text}"}}
    return body


def _error(job: dict[str, Any]) -> str:
    error = job.get("error")
    if isinstance(error, dict) and error.get("message"):
        return str(error["message"])
    if isinstance(error, str) and error:
        return error
    return f"the job ended {job.get('status', 'without a result')}"
