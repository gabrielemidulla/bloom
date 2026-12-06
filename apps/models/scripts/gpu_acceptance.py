r"""Checks shrink and regrow on a real GPU: scenarios 1 to 3 of the design.

Run it by hand, on a machine with one NVIDIA GPU, against a manager started
for it with its own data directory, `chat.default` bound to a downloaded
chat model and `image.default` to a FLUX.2 klein variant. Check first that
the variant fits whole next to what other programs use: q8_0 wants 10,243
MiB, q4_0 8,488. A short warm window keeps the run short:

    BLOOM_MODELS_TOKEN=accept BLOOM_MODELS_DATA_DIR=/srv/bloom-accept \
        BLOOM_MODELS_WARM_FOR=15 BLOOM_MODELS_ENGINE_PORT=41500 \
        uv run uvicorn app.main:app --port 4150
    uv run python scripts/gpu_acceptance.py --url http://127.0.0.1:4150 \
        --token accept --data-dir /srv/bloom-accept --warm-for 15

1. Together: a long chat stream; a 1024² picture during it. Both complete,
   the picture carries the `shared` and `tiled` notes, chat tokens keep
   coming while it draws.
2. Regrow: the shrunk image model is still loaded once chat has gone
   cold, and the next picture restarts it with all it wants: no note.
3. Alone: with nothing loaded, a picture has no note, and its warm time is
   within 15 % of sd-server's own with no budget.

Throughout, the GPU's use is sampled every 100 ms. The run fails if any
engine log gains an out-of-memory signature, any response is a 5xx without
a problem `code`, or the GPU's use ever exceeds its size less 256 MiB.
"""

import argparse
import json
import pathlib
import re
import subprocess
import sys
import threading
import time

import httpx

_PROMPT = "A lighthouse on a cliff at dusk, oil painting"
_STORY = (
    "Write a long, detailed story about a lighthouse keeper, at least "
    "two thousand words."
)
_OOM = re.compile(
    r"out of memory|cudaMalloc|CUDA error|failed to allocate|bad_alloc",
    re.IGNORECASE,
)
# sd-server's warm time for one 1024² picture, 4 steps, with no budget,
# measured by hand on an RTX 3060 (see catalog/image.yaml).
_ALONE_SECONDS = {"flux.2-klein-4b-q4_0": 6.3, "flux.2-klein-4b-q8_0": 7.0}
_SLACK_MB = 256


class Sampler:
    """Reads the GPU's use every 100 ms, in a thread, until stopped.

    Args:
        gpu: The GPU's index.
    """

    def __init__(self, gpu: int) -> None:
        self._gpu = gpu
        self.peak_mb = 0
        self.total_mb = 0
        self.over: list[str] = []
        self._process = subprocess.Popen(
            [
                "nvidia-smi",
                "--query-gpu=memory.used,memory.total",
                "--format=csv,noheader,nounits",
                f"--id={gpu}",
                "--loop-ms=100",
            ],
            stdout=subprocess.PIPE,
            text=True,
        )
        self._thread = threading.Thread(target=self._read, daemon=True)
        self._thread.start()

    def _read(self) -> None:
        for line in self._process.stdout:
            used, total = (int(part) for part in line.split(","))
            self.total_mb = total
            self.peak_mb = max(self.peak_mb, used)
            if used > total - _SLACK_MB:
                self.over.append(f"{time.strftime('%X')} used {used} MiB")

    def used_mb(self) -> int:
        """Returns the GPU's use now."""
        out = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=memory.used",
                "--format=csv,noheader,nounits",
                f"--id={self._gpu}",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        return int(out.stdout)

    def stop(self) -> None:
        """Ends the sampling."""
        self._process.terminate()
        self._thread.join(5)


class Run:
    """The manager's API, recording every failure.

    Args:
        url: The manager's base URL.
        token: Its bearer token.
        data_dir: Its data directory, where engine logs are.
    """

    def __init__(self, url: str, token: str, data_dir: pathlib.Path) -> None:
        self.client = httpx.Client(
            base_url=url,
            headers={"Authorization": f"Bearer {token}"},
            timeout=600,
        )
        self.failures: list[str] = []
        self._logs = data_dir / "logs"
        self._log_sizes = self._sizes()

    def _sizes(self) -> dict[pathlib.Path, int]:
        return {
            path: path.stat().st_size for path in self._logs.glob("**/*.log")
        }

    def check(self, ok: bool, what: str) -> None:
        """Records `what` as a failure unless `ok`."""
        print(f"  {'ok  ' if ok else 'FAIL'} {what}")
        if not ok:
            self.failures.append(what)

    def answered(self, response: httpx.Response) -> httpx.Response:
        """Fails on a 5xx without a problem `code`, then on any error."""
        if response.is_server_error:
            try:
                code = response.json().get("code")
            except json.JSONDecodeError:
                code = None
            self.check(code is not None, f"5xx has a code: {response.text}")
        response.raise_for_status()
        return response

    def loaded(self) -> list[dict]:
        """Returns `GET /loaded`."""
        return self.answered(self.client.get("/loaded")).json()

    def picture(self) -> tuple[dict, float]:
        """Draws one 1024² picture; returns the response and its time."""
        started = time.monotonic()
        response = self.client.post(
            "/v1/images/generations",
            json={
                "model": "image.default",
                "prompt": _PROMPT,
                "size": "1024x1024",
                "seed": 7,
            },
        )
        return self.answered(response).json(), time.monotonic() - started

    def unload_all(self) -> None:
        """Unloads every instance, waiting for busy ones."""
        deadline = time.monotonic() + 120
        while (loaded := self.loaded()) and time.monotonic() < deadline:
            for instance in loaded:
                if instance["state"] == "ready" and not instance["busy"]:
                    self.client.post(f"/loaded/{instance['id']}/unload")
            time.sleep(1)
        self.check(not self.loaded(), "everything unloaded")

    def ooms(self) -> list[str]:
        """Returns lines with an OOM signature the run added to engine logs."""
        found = []
        for path in self._logs.glob("**/*.log"):
            with path.open(errors="replace") as log:
                log.seek(self._log_sizes.get(path, 0))
                found.extend(
                    f"{path.name}: {line.strip()}"
                    for line in log
                    if _OOM.search(line)
                )
        return found


def _image(run: Run, when: str) -> dict | None:
    """Returns the image instance; records a failure if none is loaded."""
    image = next((i for i in run.loaded() if i["engine"] == "sdcpp"), None)
    run.check(image is not None, f"image model loaded {when}")
    return image


def together(run: Run) -> None:
    """Scenario 1: a picture while a chat streams."""
    print("1. Together")
    tokens: list[float] = []
    done = threading.Event()

    def chat() -> None:
        with run.client.stream(
            "POST",
            "/v1/chat/completions",
            json={
                "model": "chat.default",
                "messages": [{"role": "user", "content": _STORY}],
                "max_tokens": 3000,
                "stream": True,
            },
        ) as response:
            run.answered(response)
            for line in response.iter_lines():
                if line.startswith("data:") and "[DONE]" not in line:
                    tokens.append(time.monotonic())
                if line == "data: [DONE]":
                    done.set()

    streaming = threading.Thread(target=chat)
    streaming.start()
    while not tokens and streaming.is_alive():
        time.sleep(0.1)
    started = time.monotonic()
    body, seconds = run.picture()
    ended = time.monotonic()
    streaming.join()

    codes = [note["code"] for note in body.get("notes", [])]
    print(f"  picture in {seconds:.1f} s, notes {codes}")
    run.check(done.is_set(), "chat stream completed")
    run.check(
        any(started < at < ended for at in tokens),
        "chat tokens kept coming during the picture",
    )
    run.check({"shared", "tiled"} <= set(codes), "picture notes shared, tiled")
    image = _image(run, "after the chat finished")
    if image is None:
        return
    run.check(
        image["reserved_mb"] < image["estimate_mb"],
        f"image granted {image['reserved_mb']} of {image['estimate_mb']} MiB",
    )


def regrow(run: Run, warm_for: float) -> None:
    """Scenario 2: once chat is cold, the image model regrows."""
    print("2. Regrow")
    time.sleep(warm_for + 5)
    # If it is gone by now, the next picture loads it afresh: no restart.
    shrunk = _image(run, "once chat is cold")
    body, seconds = run.picture()
    image = _image(run, "after the picture")
    if image is None:
        return
    print(f"  picture in {seconds:.1f} s, granted {image['reserved_mb']} MiB")
    if shrunk is not None:
        run.check(
            image["reserved_mb"] > shrunk["reserved_mb"],
            f"restarted larger: {shrunk['reserved_mb']} MiB before",
        )
    run.check(
        image["reserved_mb"] == image["estimate_mb"], "granted all it wants"
    )
    run.check(not body.get("notes"), f"no note: {body.get('notes')}")
    run.check(not image["notes"], "no note on the instance")


def alone(run: Run, sampler: Sampler, baseline: float | None) -> None:
    """Scenario 3: alone, a picture is whole and at full speed."""
    print("3. Alone")
    image = _image(run, "before unloading everything")
    if image is None:
        return
    want, variant = image["estimate_mb"], image["variant"]
    run.unload_all()
    time.sleep(2)
    left = sampler.total_mb - sampler.used_mb()
    run.check(
        left - 512 >= want,
        f"other programs leave {left} MiB: room for {want} and the reserve",
    )
    run.picture()  # Loads it.
    body, seconds = run.picture()
    baseline = baseline or _ALONE_SECONDS.get(variant)
    print(f"  warm picture in {seconds:.1f} s (by hand: {baseline} s)")
    run.check(not body.get("notes"), f"no note: {body.get('notes')}")
    if baseline is not None:
        run.check(seconds <= 1.15 * baseline, "within 15 % of sd-server's")


def main() -> int:
    """Runs the scenarios; returns 1 if any check failed."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", default="http://127.0.0.1:4150")
    parser.add_argument("--token", required=True)
    parser.add_argument("--data-dir", type=pathlib.Path, required=True)
    parser.add_argument("--gpu", type=int, default=0)
    parser.add_argument(
        "--warm-for",
        type=float,
        default=60,
        help="the manager's BLOOM_MODELS_WARM_FOR",
    )
    parser.add_argument(
        "--baseline-seconds",
        type=float,
        help="sd-server's warm time with no budget, if not the catalog's",
    )
    args = parser.parse_args()

    sampler = Sampler(args.gpu)
    run = Run(args.url, args.token, args.data_dir)
    try:
        run.unload_all()
        together(run)
        regrow(run, args.warm_for)
        alone(run, sampler, args.baseline_seconds)
    except httpx.HTTPError as error:
        run.check(False, f"the manager answered: {error}")
    finally:
        sampler.stop()
    print("Throughout")
    print(f"  peak {sampler.peak_mb} of {sampler.total_mb} MiB")
    run.check(not sampler.over, f"never above total - 256 MiB: {sampler.over}")
    ooms = run.ooms()
    run.check(not ooms, f"no OOM signature in engine logs: {ooms}")
    print("PASS" if not run.failures else f"FAIL: {len(run.failures)}")
    return 1 if run.failures else 0


if __name__ == "__main__":
    sys.exit(main())
