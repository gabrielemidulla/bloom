"""Content-addressed blob store and the downloads that fill it.

Layout under the data directory:

    blobs/sha256/<hash>           verified files, named by their SHA-256
    blobs/sha256/<hash>.partial   a download in progress (resumable)
    models/<variant>/<path>       symlinks to blobs with the repository's file
                                  names, which engines need (split GGUFs,
                                  faster-whisper directories)
"""

import asyncio
import collections
from collections.abc import AsyncIterator, Callable
import contextlib
import dataclasses
import datetime
import enum
import hashlib
import logging
import os
import pathlib
import shutil
import time
import uuid

import httpx
import pydantic

from app import catalog

_LOG = logging.getLogger(__name__)
_CHUNK = 1 << 20
_PROGRESS_INTERVAL = 0.5


class BlobStore:
    """Files on disk, addressed by hash.

    Args:
        root: The data directory.
    """

    def __init__(self, root: pathlib.Path) -> None:
        self.root = root
        self.blobs = root / "blobs" / "sha256"
        self.models = root / "models"
        self.blobs.mkdir(parents=True, exist_ok=True)
        self.models.mkdir(parents=True, exist_ok=True)
        # A catalog download and a library import can want the same blob
        # (the SDXL VAE): each takes its turn at the one partial file.
        self._locks: dict[str, asyncio.Lock] = {}
        self._writers: collections.Counter[str] = collections.Counter()

    @contextlib.asynccontextmanager
    async def writing(self, sha256: str) -> AsyncIterator[None]:
        """Holds a blob for one writer at a time, whoever writes it."""
        lock = self._locks.setdefault(sha256, asyncio.Lock())
        self._writers[sha256] += 1
        try:
            async with lock:
                yield
        finally:
            self._writers[sha256] -= 1
            if not self._writers[sha256]:
                del self._writers[sha256]
                del self._locks[sha256]

    def blob(self, sha256: str) -> pathlib.Path:
        """Returns the path of a verified blob."""
        return self.blobs / sha256

    def partial(self, sha256: str) -> pathlib.Path:
        """Returns the path of a blob being downloaded."""
        return self.blobs / f"{sha256}.partial"

    def has(self, file: catalog.SourceFile) -> bool:
        """Returns whether a file is stored with the expected size."""
        try:
            return self.blob(file.sha256).stat().st_size == file.bytes
        except FileNotFoundError:
            return False

    def missing_bytes(self, variant: catalog.Variant) -> int:
        """Returns how many bytes of a variant are still to fetch.

        A partial file counts for what it lacks, since a download resumes it.
        """
        return sum(self.file_missing_bytes(f) for f in variant.source.files)

    def file_missing_bytes(self, file: catalog.SourceFile) -> int:
        """Returns how many bytes of one file are still to fetch."""
        if self.has(file):
            return 0
        try:
            partial = self.partial(file.sha256).stat().st_size
        except FileNotFoundError:
            partial = 0
        # A partial file longer than the file is discarded when resumed.
        return file.bytes - partial if partial <= file.bytes else file.bytes

    def variant_dir(self, variant: catalog.Variant) -> pathlib.Path:
        """Returns the directory presenting a variant's files by name.

        Creates (or repairs) the symlinks; call only when it is downloaded.
        """
        directory = self.models / variant.id
        for file in variant.source.files:
            link = directory / file.path
            link.parent.mkdir(parents=True, exist_ok=True)
            target = os.path.relpath(self.blob(file.sha256), link.parent)
            if link.is_symlink() and os.readlink(link) == target:
                continue
            link.unlink(missing_ok=True)
            link.symlink_to(target)
        return directory

    def reclaim(self, keep: set[str], keep_files: set[str]) -> tuple[int, int]:
        """Deletes every blob not referenced by a kept variant.

        Args:
            keep: Variant ids whose directories stay.
            keep_files: Blob hashes that stay (kept variants and downloads in
                progress, whose partial files also stay).

        Returns:
            Bytes freed and files deleted.
        """
        freed = removed = 0
        for path in self.blobs.iterdir():
            if path.name.removesuffix(".partial") in keep_files:
                continue
            freed += path.stat().st_size
            path.unlink()
            removed += 1
        for directory in self.models.iterdir():
            if directory.name not in keep:
                shutil.rmtree(directory)
        return freed, removed

    def remove(
        self, variant: catalog.Variant, keep_files: set[str]
    ) -> tuple[int, int]:
        """Deletes a variant's files, complete or partial, and its directory.

        Args:
            variant: The variant.
            keep_files: Blob hashes that stay because something else uses
                them (another variant that has them, a running download).

        Returns:
            Bytes freed and files deleted.
        """
        freed = removed = 0
        for file in variant.source.files:
            if file.sha256 in keep_files:
                continue
            for path in (self.blob(file.sha256), self.partial(file.sha256)):
                with contextlib.suppress(FileNotFoundError):
                    size = path.stat().st_size
                    path.unlink()
                    freed += size
                    removed += 1
        shutil.rmtree(self.models / variant.id, ignore_errors=True)
        return freed, removed

    def sizes(self) -> dict[str, int]:
        """Returns the size of every blob and partial file by name."""
        return {path.name: path.stat().st_size for path in self.blobs.iterdir()}


class DownloadStatus(enum.StrEnum):
    """Lifecycle of a download."""

    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class Download(pydantic.BaseModel):
    """A download of one variant.

    Attributes:
        id: Download id.
        model: Catalog model id.
        variant: Catalog variant id.
        status: Lifecycle state.
        bytes_total: Bytes this download fetches: what the variant still
            lacked when it started (files and parts of files already on disk
            do not count), as `POST /plan` reports it.
        bytes_done: Bytes fetched so far, out of `bytes_total`.
        error: What went wrong, for failed downloads.
        started_at: When it started.
        finished_at: When it completed, failed or was cancelled.
    """

    id: str
    model: str
    variant: str
    status: DownloadStatus
    bytes_total: int
    bytes_done: int
    error: str | None = None
    started_at: datetime.datetime
    finished_at: datetime.datetime | None = None


class DownloadError(Exception):
    """A file could not be downloaded or failed verification."""


@dataclasses.dataclass
class _Job:
    record: Download
    variant: catalog.Variant
    task: asyncio.Task | None = None


OnEvent = Callable[[str, Download], None]


class Downloader:
    """Runs downloads into a blob store.

    Args:
        store: Where files go.
        client: HTTP client used for every request (follows redirects).
        endpoint: Hugging Face base URL.
        token: Hugging Face token for gated repositories.
        on_event: Called with `progress`, `completed`, `failed` or
            `cancelled`.
    """

    def __init__(
        self,
        store: BlobStore,
        client: httpx.AsyncClient,
        endpoint: str,
        token: str | None,
        on_event: OnEvent,
    ) -> None:
        self._store = store
        self._client = client
        self._endpoint = endpoint.rstrip("/")
        self._token = token
        self._on_event = on_event
        self._jobs: dict[str, _Job] = {}

    def list(self) -> list[Download]:
        """Returns every download of this run, newest first."""
        return [job.record for job in reversed(self._jobs.values())]

    def active_files(self) -> set[str]:
        """Returns the blob hashes that running downloads may write."""
        return {
            file.sha256
            for job in self._jobs.values()
            if job.record.status is DownloadStatus.RUNNING
            for file in job.variant.source.files
        }

    def start(self, model: catalog.Model, variant: catalog.Variant) -> Download:
        """Starts downloading a variant, or returns its running download.

        A variant already in the store completes at once.
        """
        for job in self._jobs.values():
            if (
                job.variant.id == variant.id
                and job.record.status is DownloadStatus.RUNNING
            ):
                return job.record
        record = Download(
            id=uuid.uuid4().hex,
            model=model.id,
            variant=variant.id,
            status=DownloadStatus.RUNNING,
            bytes_total=self._store.missing_bytes(variant),
            bytes_done=0,
            started_at=_now(),
        )
        job = _Job(record, variant)
        self._jobs[record.id] = job
        job.task = asyncio.create_task(self._run(job))
        return record

    async def cancel(self, download_id: str) -> Download | None:
        """Cancels a running download or forgets a finished one.

        A cancelled download keeps its partial files, so it can resume.

        Returns:
            The download, or None if no download has this id.
        """
        job = self._jobs.get(download_id)
        if job is None:
            return None
        if job.record.status is DownloadStatus.RUNNING and job.task:
            job.task.cancel()
            await asyncio.gather(job.task, return_exceptions=True)
        else:
            del self._jobs[download_id]
        return job.record

    async def close(self) -> None:
        """Cancels every running download."""
        tasks = [job.task for job in self._jobs.values() if job.task]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _run(self, job: _Job) -> None:
        record = job.record
        try:
            for file in job.variant.source.files:
                async with self._store.writing(file.sha256):
                    if self._store.has(file):
                        continue
                    await self._fetch(job, file)
            self._store.variant_dir(job.variant)
        except asyncio.CancelledError:
            self._finish(record, DownloadStatus.CANCELLED, None)
            raise
        except (DownloadError, httpx.HTTPError, OSError) as error:
            _LOG.warning("Download of %s failed: %s", record.variant, error)
            self._finish(record, DownloadStatus.FAILED, _describe(error))
            return
        record.bytes_done = record.bytes_total
        _LOG.info("Downloaded %s", record.variant)
        self._finish(record, DownloadStatus.COMPLETED, None)

    def _finish(
        self, record: Download, status: DownloadStatus, error: str | None
    ) -> None:
        record.status = status
        record.error = error
        record.finished_at = _now()
        self._on_event(status.value, record)

    async def _fetch(self, job: _Job, file: catalog.SourceFile) -> None:
        """Downloads one file, resuming a partial one, and verifies it."""
        source = job.variant.source
        repo = file.hf_repo or source.hf_repo
        url = (
            f"{self._endpoint}/{repo}/resolve/"
            f"{file.revision or source.revision}/{file.path}"
        )
        partial = self._store.partial(file.sha256)
        digest = hashlib.sha256()
        offset = partial.stat().st_size if partial.exists() else 0
        if offset > file.bytes:
            partial.unlink()
            offset = 0
        if offset:
            await asyncio.to_thread(_hash_into, digest, partial)
        headers = {"Range": f"bytes={offset}-"} if offset else {}
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        record = job.record
        base = record.bytes_done
        fetched = 0
        last = 0.0
        if offset < file.bytes:
            async with self._client.stream(
                "GET", url, headers=headers
            ) as reply:
                if reply.status_code in (401, 403):
                    raise DownloadError(
                        f"{repo} refused access ({reply.status_code})"
                        "; it may be gated: accept its license on Hugging Face"
                        " and set BLOOM_MODELS_HF_TOKEN."
                    )
                reply.raise_for_status()
                if offset and reply.status_code != httpx.codes.PARTIAL_CONTENT:
                    # The server ignored the range: start over.
                    digest, offset = hashlib.sha256(), 0
                mode = "ab" if offset else "wb"
                with partial.open(mode) as output:
                    async for chunk in reply.aiter_bytes(_CHUNK):
                        output.write(chunk)
                        digest.update(chunk)
                        offset += len(chunk)
                        fetched += len(chunk)
                        # Capped: a server ignoring the range resends what
                        # was already counted as present.
                        record.bytes_done = min(
                            base + fetched, record.bytes_total
                        )
                        if time.monotonic() - last >= _PROGRESS_INTERVAL:
                            last = time.monotonic()
                            self._on_event("progress", record)
        if offset != file.bytes or digest.hexdigest() != file.sha256:
            partial.unlink(missing_ok=True)
            raise DownloadError(
                f"{file.path} from {repo} did not match the catalog "
                "(size or SHA-256); the partial file was discarded. Retry, "
                "and report it if it happens again."
            )
        partial.rename(self._store.blob(file.sha256))


def _hash_into(digest: "hashlib._Hash", path: pathlib.Path) -> None:
    with path.open("rb") as source:
        while chunk := source.read(_CHUNK):
            digest.update(chunk)


def _describe(error: Exception) -> str:
    if isinstance(error, httpx.HTTPStatusError):
        return (
            f"The server answered {error.response.status_code} for "
            f"{error.request.url}."
        )
    if isinstance(error, httpx.HTTPError):
        return f"Network error: {error}. Retrying resumes where it stopped."
    return str(error)


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)
