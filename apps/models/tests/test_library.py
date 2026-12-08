"""Tests of the library: searching sources, offers, imports and entries.

Civitai and Hugging Face are recorded answers (`fixtures/sources`), served
by `Sources`; the files are LoRAs rebuilt from recorded tensor tables.
"""

import asyncio
import collections
from collections.abc import AsyncIterator
import concurrent.futures
import contextlib
import copy
import dataclasses
import hashlib
import io
import json
import pathlib
import threading
import time

from fastapi import testclient
import httpx
from PIL import Image
import pytest

from app import hardware
from app import ledger
from app import library
from app import problems
from app import schemas
from app import tensors
from app.api import inference
from app.engines import sdcpp
from tests import conftest
from tests import loras

_FIXTURES = pathlib.Path(__file__).parent / "fixtures" / "sources"
_CIVITAI_KEY = "civitai-key-0123"
_HF_TOKEN = "hf_token_0123"


def _fixture(name: str) -> dict | list:
    return json.loads((_FIXTURES / name).read_text())


def _picture() -> bytes:
    out = io.BytesIO()
    # Black on the left, white on the right: blurring greys the edge.
    picture = Image.new("RGB", (64, 32), (0, 0, 0))
    picture.paste((255, 255, 255), (32, 0, 64, 32))
    picture.save(out, format="PNG")
    return out.getvalue()


class Sources:
    """Civitai at `civitai.com`, its files and pictures, and Hugging Face.

    Attributes:
        models: Civitai models by id, as `/models/{id}` answers.
        versions: Civitai versions by id.
        files: Each file's bytes, by Civitai version id or HF repo.
        hf_models: Hugging Face repositories' `/api/models/{repo}`.
        pages: Each source's answer to a search with a cursor, by the
            cursor; a cursor not there gets an empty last page.
        busy: Whether every source answers 429.
        requests: Every request, with the headers it carried.
    """

    def __init__(self) -> None:
        search = _fixture("civitai-search.json")
        self.search = search
        self.models = {m["id"]: copy.deepcopy(m) for m in search["items"]}
        self.versions: dict[int, dict] = {}
        self.files: dict[str, bytes] = {}
        self.hf_search = _fixture("hf-search.json")
        self.hf_models: dict[str, dict] = {}
        self.pages: dict[str, dict | list] = {}
        self.busy = False
        self.requests: list[httpx.Request] = []
        # Where Civitai's download redirects, and what it answers instead.
        self.download_to = "https://files.test"
        self.download_status: int | None = None
        # The address the file host's answers come from, as a real
        # connection would say it.
        self.files_peer: str | None = None

    def add_civitai(
        self, content: bytes, *, model: dict | None = None, **version: object
    ) -> str:
        """Serves a file as the recorded version, changed as given."""
        found = copy.deepcopy(_fixture("civitai-version.json"))
        found.update(version)
        record = copy.deepcopy(self.models[found["modelId"]])
        record["nsfwLevel"] = 1
        record.update(model or {})
        self.models[record["id"]] = record
        main = found["files"][0]
        main["sizeKB"] = len(content) / 1024
        main["hashes"]["SHA256"] = hashlib.sha256(content).hexdigest().upper()
        self.versions[found["id"]] = found
        self.files[str(found["id"])] = content
        return str(found["id"])

    def add_hf(self, content: bytes, **change: object) -> str:
        """Serves a file as the recorded Hugging Face LoRA."""
        found = copy.deepcopy(_fixture("hf-model.json"))
        found.update(change)
        sibling = found["siblings"][-1]
        sibling["lfs"]["size"] = sibling["size"] = len(content)
        sibling["lfs"]["sha256"] = hashlib.sha256(content).hexdigest()
        self.hf_models[found["id"]] = found
        self.files[found["id"]] = content
        return found["id"].replace("/", "--")

    def __call__(  # noqa: PLR0911 (one answer per endpoint)
        self, request: httpx.Request
    ) -> httpx.Response | None:
        host, path = request.url.host, request.url.path
        if host not in (
            "civitai.com",
            "files.test",
            "image.civitai.com",
            "cdn.test",
        ) and not (host == "huggingface.test" and "/api/" in path):
            if not (host == "huggingface.test" and "/resolve/" in path):
                return None
            if path.split("/resolve/")[0].strip("/") not in self.hf_models:
                return None
        self.requests.append(request)
        if self.busy:
            return httpx.Response(429, headers={"Retry-After": "30"})
        if host == "civitai.com":
            return self._civitai(request)
        if host == "image.civitai.com":
            return httpx.Response(200, content=_picture())
        if host in ("files.test", "cdn.test"):
            content = self.files[path.strip("/")]
            start = int(
                request.headers.get("range", "bytes=0-")[6:].rstrip("-")
            )
            return httpx.Response(
                206 if start else 200,
                content=content[start:],
                extensions=(
                    {"network_stream": _Peer(self.files_peer)}
                    if self.files_peer
                    else {}
                ),
            )
        if "/resolve/" in path:
            repo = path.split("/resolve/")[0].strip("/")
            return httpx.Response(
                302, headers={"location": f"https://cdn.test/{repo}"}
            )
        if path == "/api/models":
            if "cursor" in request.url.params:
                found = self.pages.get(request.url.params["cursor"], [])
                return httpx.Response(200, json=found)
            return httpx.Response(
                200,
                json=self.hf_search,
                headers={
                    "link": "<https://huggingface.test/api/models?cursor=abc>; "
                    'rel="next"'
                },
            )
        repo = path.removeprefix("/api/models/")
        if repo not in self.hf_models:
            return httpx.Response(404)
        return httpx.Response(200, json=self.hf_models[repo])

    def _civitai(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/v1/models":
            cursor = request.url.params.get("cursor")
            last = {"items": [], "metadata": {}}
            found = self.pages.get(cursor, last) if cursor else self.search
            return httpx.Response(200, json=found)
        if path.startswith("/api/v1/models/"):
            found = self.models.get(int(path.rsplit("/", 1)[1]))
            return httpx.Response(200 if found else 404, json=found or {})
        if path.startswith("/api/v1/model-versions/"):
            found = self.versions.get(int(path.rsplit("/", 1)[1]))
            return httpx.Response(200 if found else 404, json=found or {})
        if path.startswith("/api/download/models/"):
            version = path.rsplit("/", 1)[1]
            if self.download_status:
                return httpx.Response(self.download_status)
            return httpx.Response(
                307, headers={"location": f"{self.download_to}/{version}"}
            )
        return httpx.Response(404)


class _Peer:
    """A connection's stream, as httpcore hands it on, from an address."""

    def __init__(self, address: str) -> None:
        self.address = address

    def get_extra_info(self, info: str) -> object:
        return (self.address, 443) if info == "server_addr" else None


@pytest.fixture
def sources(network: conftest.FakeNetwork) -> Sources:
    found = Sources()
    network.sources = found
    return found


@pytest.fixture
def catalog_dir(
    catalog_dir: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> pathlib.Path:
    """The test catalog with two SDXL models, its painter one of SD 3.5.

    `painter-xl` is SDXL's own layers, in one `model` file with a VAE from
    another repository, as SDXL Lightning is: the model SDXL checkpoints
    start from. `painter-small` claims SDXL but has a pruned SD 1.5's, so
    SDXL LoRAs miss half of it. Bloom takes no LoRAs for SD 3.5.
    """
    found = json.loads((catalog_dir / "test.yaml").read_text())
    painter = next(m for m in found["models"] if m["id"] == "painter")
    painter["family"] = "sd3"
    for model_id, base in (
        ("painter-xl", "base-sdxl"),
        ("painter-small", "base-sdxs"),
    ):
        repo = f"org/{model_id}"
        monkeypatch.setitem(
            conftest.FILES, repo, {"unet.safetensors": loras.base(base)}
        )
        extra = copy.deepcopy(painter)
        extra["id"] = model_id
        extra["name"] = model_id.replace("-", " ").title()
        extra["family"] = "sdxl"
        variant = extra["variants"][0]
        variant["id"] = f"{model_id}-f16"
        variant["source"]["hf_repo"] = repo
        content = conftest.FILES[repo]["unet.safetensors"]
        variant["source"]["files"][0] = {
            "path": "unet.safetensors",
            "bytes": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
            "component": "model"
            if model_id == "painter-xl"
            else "diffusion_model",
        }
        if model_id == "painter-xl":
            variant["source"]["files"][1:] = [_VAE]
        found["models"].append(extra)
    (catalog_dir / "test.yaml").write_text(json.dumps(found))
    return catalog_dir


_VAE_BYTES = conftest.FILES["org/vae"]["vae/model.safetensors"]
_VAE = {
    "path": "vae/model.safetensors",
    "bytes": len(_VAE_BYTES),
    "sha256": hashlib.sha256(_VAE_BYTES).hexdigest(),
    "component": "vae",
    "hf_repo": "org/vae",
    "revision": conftest.REVISION,
}


def _settings(client: testclient.TestClient, **change: object) -> dict:
    reply = client.patch("/library/settings", json=change)
    assert reply.status_code == 200, reply.text
    return reply.json()


def _wait(client: testclient.TestClient, import_id: str) -> dict:
    for _ in range(500):
        found = next(
            i
            for i in client.get("/library/imports").json()
            if i["id"] == import_id
        )
        if found["status"] != "running":
            return found
        time.sleep(0.01)
    raise AssertionError("import did not finish")


def _add(client: testclient.TestClient, source: str, version: str) -> dict:
    reply = client.post(
        "/library/imports", json={"source": source, "id": version}
    )
    assert reply.status_code == 202, reply.text
    return _wait(client, reply.json()["id"])


def test_search_lists_civitai_loras_up_to_pg13_by_default(
    client: testclient.TestClient, sources: Sources
) -> None:
    page = client.get("/library/search", params={"q": "detail"}).json()

    # The recorded page: nsfwLevel 5, 7, 3 and 31.
    assert [card["name"] for card in page["items"]] == [
        "xl_more_art-full / xl_real / Enhancer"
    ]
    card = page["items"][0]
    assert card["family"] == "sdxl"
    assert card["url"].startswith("https://civitai.com/models/124347")
    # Its first picture is rated PG.
    assert card["thumbnail"] and card["blurred"] is False
    # Its next page, asked for too, was its last.
    assert page["next"] is None
    sent = sources.requests[0]
    assert sent.url.params["query"] == "detail"
    assert sent.url.params["nsfw"] == "false"
    assert "SDXL 1.0" in sent.url.params.get_list("baseModels")
    # Nothing is sent with a key to search.
    assert "authorization" not in sent.headers


def test_search_asks_civitai_for_a_full_page_in_the_order_asked(
    client: testclient.TestClient, sources: Sources
) -> None:
    page = client.get(
        "/library/search",
        params={
            "sort": "likes",
            "period": "week",
            "tag": "style",
            "creator": "w4r10ck",
            "lora_type": "locon",
        },
    ).json()

    sent = sources.requests[0].url.params
    assert sent["limit"] == "100"
    assert sent["sort"] == "Most Liked"
    assert sent["period"] == "Week"
    assert sent["tag"] == "style"
    assert sent["username"] == "w4r10ck"
    assert sent.get_list("types") == ["LoCon"]
    # Filters narrow what the admin allows; they never widen it.
    assert sent["nsfw"] == "false"
    card = page["items"][0]
    assert (card["downloads"], card["likes"]) == (112309, 6915)
    assert card["updated_at"].startswith("2023-")


def test_search_asks_again_until_a_page_has_enough(
    client: testclient.TestClient, sources: Sources
) -> None:
    # The first page has one LoRA Bloom can list; the next has the rest.
    more = copy.deepcopy(sources.search)
    for index, model in enumerate(more["items"]):
        model["id"] += 1000
        model["nsfwLevel"] = 1
        for version in model["modelVersions"]:
            version["id"] += 1000 + index
    more["metadata"] = {}
    sources.pages[sources.search["metadata"]["nextCursor"]] = more

    page = client.get("/library/search").json()

    assert len(sources.requests) == 2
    assert sources.requests[1].url.params["cursor"] == "102572|10660|229213"
    assert len(page["items"]) == 1 + len(more["items"])
    assert page["next"] is None


def test_search_asks_at_most_three_times_and_says_where_it_stopped(
    client: testclient.TestClient, sources: Sources
) -> None:
    # Every page after the first has nothing Bloom can list, and more.
    for cursor, after in (("102572|10660|229213", "b"), ("b", "c")):
        sources.pages[cursor] = {
            "items": [],
            "metadata": {"nextCursor": after},
        }

    page = client.get("/library/search").json()

    assert len(sources.requests) == 3
    assert len(page["items"]) == 1
    assert page["next"] == "c"


@pytest.mark.parametrize(
    "failure",
    [
        httpx.Response(429, headers={"Retry-After": "30"}),
        httpx.Response(500),
        httpx.ConnectError("no route to host"),
        "silent",
    ],
)
def test_search_keeps_what_it_found_when_a_later_call_fails(
    client: testclient.TestClient,
    network: conftest.FakeNetwork,
    failure: httpx.Response | Exception | str,
) -> None:
    found = Sources()

    async def silent() -> AsyncIterator[bytes]:
        # What httpx raises when the read timeout passes mid-body.
        raise httpx.ReadTimeout("no answer")
        yield b""

    def fails_after_one(request: httpx.Request) -> httpx.Response | None:
        if "cursor" not in request.url.params:
            return found(request)
        if failure == "silent":
            return httpx.Response(200, content=silent())
        if isinstance(failure, Exception):
            raise failure
        return failure

    network.sources = fails_after_one

    page = client.get("/library/search").json()

    assert len(page["items"]) == 1
    # The cursor that failed: the next page asks it again.
    assert page["next"] == "102572|10660|229213"


def test_search_stops_when_the_source_hands_back_the_same_cursor(
    client: testclient.TestClient, sources: Sources
) -> None:
    cursor = sources.search["metadata"]["nextCursor"]
    sources.pages[cursor] = {"items": [], "metadata": {"nextCursor": cursor}}

    page = client.get("/library/search").json()

    assert len(sources.requests) == 2
    assert page["next"] is None


def test_searches_ask_the_source_two_at_a_time(
    client: testclient.TestClient,
    network: conftest.FakeNetwork,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    found = Sources()
    at_once = []
    asking = 0

    async def slow(request: httpx.Request) -> httpx.Response:
        nonlocal asking
        asking += 1
        at_once.append(asking)
        await asyncio.sleep(0.05)
        asking -= 1
        return found(request) or httpx.Response(404)

    original = conftest.FakeNetwork.__call__

    async def routed(
        self: conftest.FakeNetwork, request: httpx.Request
    ) -> httpx.Response:
        if request.url.host == "civitai.com":
            return await slow(request)
        return await original(self, request)

    del network  # Answered through its class, below.
    monkeypatch.setattr(conftest.FakeNetwork, "__call__", routed)

    with concurrent.futures.ThreadPoolExecutor(5) as pool:
        replies = list(
            pool.map(
                lambda q: client.get("/library/search", params={"q": q}),
                ["a", "b", "c", "d", "e"],
            )
        )

    assert all(reply.status_code == 200 for reply in replies)
    assert max(at_once) <= 2


@pytest.mark.parametrize(
    "params",
    [
        {"source": "civitai", "sort": "updated"},
        {"source": "hf", "period": "month"},
        {"source": "hf", "lora_type": "dora"},
    ],
)
def test_search_refuses_what_the_source_cannot_do(
    client: testclient.TestClient, sources: Sources, params: dict
) -> None:
    reply = client.get("/library/search", params=params)

    assert reply.status_code == 400
    assert reply.json()["code"] == "filter_unsupported"
    assert not sources.requests


@pytest.mark.parametrize(
    "params",
    [
        {"sort": "Most Downloaded"},
        {"period": "AllTime"},
        {"lora_type": "checkpoint"},
        {"tag": "a&nsfw=true"},
        {"tag": "x" * 65},
        {"creator": "someone/else"},
        {"browsingLevel": "31"},
    ],
)
def test_search_takes_nothing_it_would_pass_on_unchecked(
    client: testclient.TestClient, sources: Sources, params: dict
) -> None:
    reply = client.get("/library/search", params=params)

    assert reply.status_code == 422
    assert not sources.requests


def test_search_shows_more_up_to_the_admins_ceiling(
    client: testclient.TestClient, sources: Sources
) -> None:
    _settings(client, max_level="x")
    x_only = client.get("/library/search").json()
    _settings(client, max_level="xxx")
    xxx = client.get("/library/search").json()

    names = [card["name"] for card in x_only["items"]]
    assert "Detail Tweaker XL" in names
    assert not any(name.startswith("Hands XL") for name in names)  # XXX
    assert any(c["name"].startswith("Hands XL") for c in xxx["items"])
    assert sources.requests[0].url.params["nsfw"] == "true"


def _names(client: testclient.TestClient, *rating: str) -> list[str]:
    reply = client.get("/library/search", params={"rating": list(rating)})
    assert reply.status_code == 200, reply.text
    return [card["name"] for card in reply.json()["items"]]


def test_a_rating_narrows_the_search_by_each_results_most_mature_level(
    client: testclient.TestClient, sources: Sources
) -> None:
    _settings(client, max_level="xxx", allow_real_people=True)
    everything = _names(client)
    by_level = {
        level: _names(client, level) for level in ("pg13", "r", "x", "xxx")
    }

    # The recorded page: nsfwLevel 5 and 7 (most mature R), 3 and 31.
    assert by_level["pg13"] == ["xl_more_art-full / xl_real / Enhancer"]
    assert len(by_level["r"]) == 2
    assert by_level["x"] == []
    assert len(by_level["xxx"]) == 1
    assert sorted(sum(by_level.values(), [])) == sorted(everything)
    assert sorted(_names(client, "pg13", "xxx")) == sorted(
        by_level["pg13"] + by_level["xxx"]
    )
    # Civitai filters PG-13 and below itself, so a call is not spent.
    sources.requests.clear()
    _names(client, "pg13")
    assert sources.requests[0].url.params["nsfw"] == "false"
    sources.requests.clear()
    _names(client, "pg13", "r")
    assert sources.requests[0].url.params["nsfw"] == "true"


def test_a_rating_counts_what_is_not_rated_yet_as_r(
    client: testclient.TestClient, sources: Sources
) -> None:
    _settings(client, max_level="r")
    for model in sources.search["items"]:
        model["nsfwLevel"] = 0
        model["poi"] = False

    assert _names(client, "pg13") == []
    assert len(_names(client, "r")) == len(sources.search["items"])


def test_a_model_its_maker_marked_mature_counts_as_xxx(
    client: testclient.TestClient, sources: Sources
) -> None:
    # Civitai gives such a model 60: R, X, XXX and a bit past them.
    for model in sources.search["items"]:
        model["nsfwLevel"] = 60
        model["poi"] = False

    _settings(client, max_level="x")
    assert _names(client) == []
    _settings(client, max_level="xxx")
    assert _names(client, "x") == []
    assert len(_names(client, "xxx")) == len(sources.search["items"])


def test_a_rating_narrows_every_page_a_search_asks_for(
    client: testclient.TestClient, sources: Sources
) -> None:
    _settings(client, max_level="r")
    more = copy.deepcopy(sources.search)
    for index, model in enumerate(more["items"]):
        model["id"] += 1000
        model["nsfwLevel"] = 1 if index % 2 else 4
        model["poi"] = False
        for version in model["modelVersions"]:
            version["id"] += 1000 + index
    more["metadata"] = {}
    sources.pages[sources.search["metadata"]["nextCursor"]] = more

    found = client.get("/library/search", params={"rating": "pg13"}).json()

    assert len(sources.requests) == 2
    levels = {
        str(version["id"]): model["nsfwLevel"]
        for model in more["items"]
        for version in model["modelVersions"]
    }
    later = [card for card in found["items"] if card["id"] in levels]
    assert later
    assert all(levels[card["id"]] == 1 for card in later)


@pytest.mark.parametrize(
    ("ceiling", "past"),
    [("pg13", "r"), ("r", "x"), ("x", "xxx"), ("pg13", "xxx")],
)
def test_a_rating_past_the_ceiling_is_refused_and_asks_nothing(
    client: testclient.TestClient,
    sources: Sources,
    ceiling: str,
    past: str,
) -> None:
    _settings(client, max_level=ceiling)

    reply = client.get("/library/search", params={"rating": ["pg13", past]})

    assert reply.status_code == 400
    assert reply.json()["code"] == "rating_above_ceiling"
    assert "Models › Find › Settings" in reply.json()["detail"]
    assert not sources.requests


def test_hugging_face_takes_no_rating(
    client: testclient.TestClient, sources: Sources
) -> None:
    reply = client.get(
        "/library/search", params={"source": "hf", "rating": "pg13"}
    )

    assert reply.status_code == 400
    assert reply.json()["code"] == "filter_unsupported"
    assert not sources.requests


def test_a_first_call_that_finds_enough_answers_at_once(
    client: testclient.TestClient, sources: Sources
) -> None:
    template = next(
        model for model in sources.search["items"] if model["nsfwLevel"] == 3
    )
    many = []
    for index in range(20):
        model = copy.deepcopy(template)
        model["id"] += 1000 + index
        model["name"] = f"Found {index}"
        for version in model["modelVersions"]:
            version["id"] += 1000 + index
        many.append(model)
    sources.search["items"] = many

    page = client.get("/library/search").json()

    assert len(sources.requests) == 1
    assert len(page["items"]) == 20
    assert page["next"] == "102572|10660|229213"


def test_search_refuses_a_family_bloom_takes_no_loras_for(
    client: testclient.TestClient, sources: Sources
) -> None:
    reply = client.get("/library/search", params={"family": "sd3"})

    assert reply.status_code == 400
    assert reply.json()["code"] == "family_unsupported"
    assert not sources.requests


def test_search_passes_on_a_sources_rate_limit(
    client: testclient.TestClient, sources: Sources
) -> None:
    sources.busy = True

    reply = client.get("/library/search")

    assert reply.status_code == 429
    assert reply.json()["code"] == "source_rate_limited"
    assert reply.headers["retry-after"] == "30"
    assert "30 seconds" in reply.json()["detail"]


def test_search_says_when_a_source_is_unreachable(
    client: testclient.TestClient, network: conftest.FakeNetwork
) -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route to host")

    network.sources = down

    reply = client.get("/library/search")

    assert reply.status_code == 502
    assert reply.json()["code"] == "source_unreachable"


def test_offer_says_what_a_file_is_before_it_downloads(
    client: testclient.TestClient, sources: Sources
) -> None:
    content = loras.lora("lora-sdxl")
    version = sources.add_civitai(content, trainedWords=["detailed"])

    offer = client.get(f"/library/sources/civitai/versions/{version}").json()

    assert offer["name"] == "Detail Tweaker XL"
    assert offer["creator"] == "w4r10ck"
    assert offer["family"] == "sdxl" and offer["family_name"] == "SDXL"
    assert offer["trained_on"] == "SDXL 1.0"
    assert offer["bytes"] == len(content)
    assert offer["disk_free_after_bytes"] == (
        offer["disk_free_bytes"] - len(content)
    )
    assert offer["trained_words"] == ["detailed"]
    assert (offer["downloads"], offer["likes"]) == (471799, 43910)
    assert offer["license"]["terms"] == [
        "Credit its creator when you share what you make with it.",
        "You may sell pictures you make with it.",
        "You may share changed versions of it, under these same terms.",
    ]
    assert offer["license"]["base"] == [
        "Painter Xl: Apache-2.0, commercial use allowed",
        "Painter Small: Apache-2.0, commercial use allowed",
    ]
    assert offer["refusal"] is None
    assert not any(r.url.host == "files.test" for r in sources.requests)


@pytest.mark.parametrize(
    ("model", "version", "file", "code"),
    [
        ({"type": "Controlnet"}, {}, {}, "kind_unsupported"),
        ({"mode": "Archived"}, {}, {}, "version_unavailable"),
        ({"mode": "TakenDown"}, {}, {}, "version_unavailable"),
        ({"poi": True}, {}, {}, "real_person"),
        ({"nsfwLevel": 4}, {}, {}, "too_mature"),
        ({"nsfwLevel": 16}, {}, {}, "too_mature"),
        # Not rated yet: R, past the default ceiling.
        ({"nsfwLevel": 0}, {}, {}, "too_mature"),
        ({"minor": True, "nsfwLevel": 4}, {}, {}, "minor_mature"),
        ({}, {"baseModel": "SD 3.5 Medium"}, {}, "family_unsupported"),
        ({}, {"baseModel": "Wan Video"}, {}, "family_unsupported"),
        ({}, {}, {"metadata": {"format": "PickleTensor"}}, "unsafe_format"),
        ({}, {}, {"pickleScanResult": "Pending"}, "scan_failed"),
        ({}, {"usageControl": "Generation"}, {}, "not_downloadable"),
    ],
)
def test_offer_refuses_what_bloom_will_not_add(
    client: testclient.TestClient,
    sources: Sources,
    model: dict,
    version: dict,
    file: dict,
    code: str,
) -> None:
    found = sources.add_civitai(b"x", model=model, **version)
    sources.versions[int(found)]["files"][0].update(file)

    offer = client.get(f"/library/sources/civitai/versions/{found}").json()
    reply = client.post(
        "/library/imports", json={"source": "civitai", "id": found}
    )

    assert offer["refusal"]["code"] == code
    assert reply.status_code == 409
    assert reply.json()["code"] == code
    assert reply.json()["detail"] == offer["refusal"]["detail"]


@pytest.mark.parametrize("level", [4, 8, 16])
def test_a_minor_is_refused_past_pg13_at_every_ceiling(
    client: testclient.TestClient, sources: Sources, level: int
) -> None:
    _settings(client, max_level="xxx", allow_real_people=True)
    found = sources.add_civitai(b"x", model={"minor": True, "nsfwLevel": level})

    offer = client.get(f"/library/sources/civitai/versions/{found}").json()

    assert offer["refusal"]["code"] == "minor_mature"


@pytest.mark.parametrize(
    ("file", "code"),
    [
        ({"metadata": {"format": "PickleTensor"}}, "unsafe_format"),
        ({"virusScanResult": "Danger"}, "scan_failed"),
    ],
)
def test_unsafe_files_are_refused_whatever_the_settings(
    client: testclient.TestClient, sources: Sources, file: dict, code: str
) -> None:
    _settings(client, max_level="xxx", allow_real_people=True)
    found = sources.add_civitai(b"x")
    sources.versions[int(found)]["files"][0].update(file)

    offer = client.get(f"/library/sources/civitai/versions/{found}").json()

    assert offer["refusal"]["code"] == code


def test_an_admin_may_allow_real_people(
    client: testclient.TestClient, sources: Sources
) -> None:
    found = sources.add_civitai(b"x", model={"poi": True})
    refused = client.get(f"/library/sources/civitai/versions/{found}").json()
    _settings(client, allow_real_people=True)

    offer = client.get(f"/library/sources/civitai/versions/{found}").json()

    assert "Models › Find › Settings" in refused["refusal"]["detail"]
    # A real person's picture, PG or not, is blurred while refused.
    assert refused["thumbnail"] and refused["blurred"] is True
    assert offer["refusal"] is None
    assert offer["blurred"] is False


def test_xxx_is_offered_only_when_the_admin_allows_it(
    client: testclient.TestClient, sources: Sources
) -> None:
    found = sources.add_civitai(b"x", model={"nsfwLevel": 16})
    _settings(client, max_level="x")
    refused = client.get(f"/library/sources/civitai/versions/{found}").json()
    _settings(client, max_level="xxx")

    offer = client.get(f"/library/sources/civitai/versions/{found}").json()

    assert refused["refusal"]["code"] == "too_mature"
    assert offer["refusal"] is None


@pytest.mark.parametrize(
    ("total_gib", "free_gib", "refused"),
    [
        # A tenth of a small disk.
        (50, 5.001, True),
        (50, 6, False),
        # 10 GiB of a large one.
        (500, 10.001, True),
        (500, 11, False),
    ],
)
def test_offer_refuses_what_would_leave_the_disk_too_full(
    client: testclient.TestClient,
    sources: Sources,
    total_gib: int,
    free_gib: float,
    refused: bool,
) -> None:
    usage = collections.namedtuple("usage", "total used free")
    rt = client.app.state.runtime
    rt.library.disk_usage = lambda path: usage(
        total_gib * 2**30, 0, int(free_gib * 2**30)
    )
    found = sources.add_civitai(b"x" * (2 * 2**20))

    offer = client.get(f"/library/sources/civitai/versions/{found}").json()

    floor = min(10, total_gib // 10) * 2**30
    if refused:
        assert offer["refusal"]["code"] == "disk_full"
        assert f"{floor / 1e9:.1f} GB" in offer["refusal"]["detail"]
    else:
        assert offer["refusal"] is None


def test_offer_of_an_unknown_version_is_not_found(
    client: testclient.TestClient, sources: Sources
) -> None:
    del sources
    for version in ("999", "not-a-number"):
        reply = client.get(f"/library/sources/civitai/versions/{version}")

        assert reply.status_code == 404
        assert reply.json()["code"] == "not_found"


def test_an_import_downloads_checks_and_adds_a_lora(
    client: testclient.TestClient, sources: Sources, data_dir: pathlib.Path
) -> None:
    content = loras.lora("lora-sdxl")
    version = sources.add_civitai(content, trainedWords=["detailed"])

    done = _add(client, "civitai", version)

    assert done["status"] == "completed", done
    assert done["bytes_done"] == done["bytes_total"] == len(content)
    entries = client.get("/library/entries").json()
    assert [e["id"] for e in entries] == [f"civitai-{version}"]
    entry = entries[0]
    assert entry["family"] == "sdxl"
    assert entry["covers"] == ["model", "text_encoder"]
    assert entry["trained_words"] == ["detailed"]
    assert entry["in_use"] is False
    sha256 = hashlib.sha256(content).hexdigest()
    assert entry["sha256"] == sha256
    assert (data_dir / "blobs" / "sha256" / sha256).read_bytes() == content
    written = data_dir / "catalog" / "added" / f"civitai-{version}.yaml"
    assert "origin:" in written.read_text()
    # It is offered as added, and cannot be added twice.
    offer = client.get(f"/library/sources/civitai/versions/{version}").json()
    assert offer["added"] == f"civitai-{version}"
    again = client.post(
        "/library/imports", json={"source": "civitai", "id": version}
    )
    assert again.json()["code"] == "already_added"


def test_entries_outlive_a_restart(
    client: testclient.TestClient, sources: Sources, data_dir: pathlib.Path
) -> None:
    version = sources.add_civitai(loras.lora("lora-sdxl"))
    _add(client, "civitai", version)
    rt = client.app.state.runtime

    again = library.Library(
        data_dir, rt.catalog, rt.store, rt.state, rt.client, None, conftest.HF
    )

    assert list(again.entries) == [f"civitai-{version}"]


def test_an_import_stops_at_the_size_the_source_gave(
    client: testclient.TestClient, sources: Sources, data_dir: pathlib.Path
) -> None:
    version = sources.add_civitai(b"x" * 4096)
    sources.files[version] = b"x" * (4096 + 2048)

    done = _add(client, "civitai", version)

    assert done["status"] == "failed"
    assert done["error"]["code"] == "too_large"
    assert not list((data_dir / "blobs" / "sha256").iterdir())


def test_an_import_throws_away_a_file_whose_hash_differs(
    client: testclient.TestClient, sources: Sources, data_dir: pathlib.Path
) -> None:
    content = loras.lora("lora-sdxl")
    version = sources.add_civitai(content)
    sources.files[version] = bytes(len(content))

    done = _add(client, "civitai", version)

    assert done["error"]["code"] == "hash_mismatch"
    assert not list((data_dir / "blobs" / "sha256").iterdir())


def test_an_import_throws_away_a_file_that_is_not_safetensors(
    client: testclient.TestClient, sources: Sources, data_dir: pathlib.Path
) -> None:
    version = sources.add_civitai(b"\x80\x02}q\x00 pickle" * 10)

    done = _add(client, "civitai", version)

    assert done["error"]["code"] == "invalid_file"
    assert not list((data_dir / "blobs" / "sha256").iterdir())
    assert client.get("/library/entries").json() == []


def test_an_import_trusts_the_layers_over_the_sources_family(
    client: testclient.TestClient, sources: Sources
) -> None:
    # An SD 1.5 LoRA its page says is for SDXL.
    version = sources.add_civitai(loras.lora("lora-sd1"))

    done = _add(client, "civitai", version)

    assert done["status"] == "completed", done
    entry = client.get("/library/entries").json()[0]
    assert (entry["family"], entry["trained_on"]) == ("sd1", "SDXL 1.0")


def test_an_import_refuses_a_lora_that_misses_an_installed_model(
    client: testclient.TestClient, sources: Sources
) -> None:
    conftest.download(client, "painter-xl-f16")
    conftest.download(client, "painter-small-f16")
    version = sources.add_civitai(loras.lora("lora-sdxl"))

    done = _add(client, "civitai", version)

    assert done["error"]["code"] == "lora_incompatible"
    assert "Painter Small" in done["error"]["detail"]


def test_an_import_covering_installed_models_is_added(
    client: testclient.TestClient, sources: Sources
) -> None:
    conftest.download(client, "painter-xl-f16")
    version = sources.add_civitai(loras.lora("lora-sdxl"))

    done = _add(client, "civitai", version)

    assert done["status"] == "completed", done


@pytest.mark.parametrize(
    "target",
    [
        "http://civitai.com/plain",
        "https://127.0.0.1",
        "https://169.254.169.254",
        "https://10.0.0.2",
        "https://localhost",
        "https://localhost.",
        "https://LOCALHOST",
        # Spellings the system resolver reads as 127.0.0.1.
        "https://2130706433",
        "https://0x7f000001",
        "https://127.1",
    ],
)
def test_a_redirect_to_plain_http_or_this_network_is_refused(
    client: testclient.TestClient, sources: Sources, target: str
) -> None:
    _settings(client, civitai_key=_CIVITAI_KEY)
    sources.download_to = target
    version = sources.add_civitai(loras.lora("lora-sdxl"))

    found = _add(client, "civitai", version)

    assert found["status"] == "failed"
    assert found["error"]["code"] == "source_error"
    assert not [r for r in sources.requests if r.url.scheme == "http"]


@pytest.mark.parametrize(
    ("peer", "status"),
    [
        # A name that resolves to this machine or network, or comes to.
        ("127.0.0.1", "failed"),
        ("192.168.1.20", "failed"),
        ("::1", "failed"),
        ("::ffff:10.0.0.2", "failed"),
        ("93.184.215.14", "completed"),
    ],
)
def test_a_redirect_is_refused_by_the_address_it_connected_to(
    client: testclient.TestClient, sources: Sources, peer: str, status: str
) -> None:
    sources.files_peer = peer
    version = sources.add_civitai(loras.lora("lora-sdxl"))

    found = _add(client, "civitai", version)

    assert found["status"] == status, found
    if status == "failed":
        assert found["error"]["code"] == "source_error"


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"download_status": 401}, "key_required"),
        ({"download_status": 404}, "not_found"),
    ],
)
def test_a_refused_download_ends_the_import(
    client: testclient.TestClient,
    sources: Sources,
    change: dict,
    code: str,
) -> None:
    # With a key the offer does not ask the download first: a key Civitai
    # turns down still fails the import.
    _settings(client, civitai_key=_CIVITAI_KEY)
    version = sources.add_civitai(loras.lora("lora-sdxl"))
    for name, value in change.items():
        setattr(sources, name, value)

    found = _add(client, "civitai", version)
    again = client.post(
        "/library/imports", json={"source": "civitai", "id": version}
    )

    assert (found["status"], found["error"]["code"]) == ("failed", code)
    assert again.json()["id"] != found["id"]


@pytest.mark.parametrize("sha256", ["", "../../state.sqlite3", "ab" * 31])
def test_a_file_without_a_sound_hash_is_refused_before_it_downloads(
    client: testclient.TestClient,
    sources: Sources,
    data_dir: pathlib.Path,
    sha256: str,
) -> None:
    version = sources.add_civitai(loras.lora("lora-sdxl"))
    sources.versions[int(version)]["files"][0]["hashes"]["SHA256"] = sha256

    reply = client.post(
        "/library/imports", json={"source": "civitai", "id": version}
    )

    assert reply.status_code == 409
    assert reply.json()["code"] == "no_hash"
    assert client.get("/library/imports").json() == []
    assert not any(r.url.host == "files.test" for r in sources.requests)
    assert data_dir.exists()


def test_a_crafted_header_fails_the_import_in_words(
    client: testclient.TestClient, sources: Sources
) -> None:
    raw = b'{"__metadata__":' + b"[" * 100_000 + b"]" * 100_000 + b"}"
    content = len(raw).to_bytes(8, "little") + raw
    version = sources.add_civitai(content)

    found = _add(client, "civitai", version)

    assert (found["status"], found["error"]["code"]) == (
        "failed",
        "invalid_file",
    )


def test_a_key_goes_to_its_own_host_and_never_along_a_redirect(
    client: testclient.TestClient, sources: Sources
) -> None:
    _settings(client, civitai_key=_CIVITAI_KEY, hf_token=_HF_TOKEN)
    version = sources.add_civitai(loras.lora("lora-sdxl"))

    _add(client, "civitai", version)

    sent = {
        (r.url.host, r.url.path): r.headers.get("authorization")
        for r in sources.requests
    }
    assert sent[("civitai.com", f"/api/download/models/{version}")] == (
        f"Bearer {_CIVITAI_KEY}"
    )
    assert sent[("files.test", f"/{version}")] is None
    elsewhere = [r for r in sources.requests if r.url.host != "civitai.com"]
    assert elsewhere
    assert all("authorization" not in r.headers for r in elsewhere)


def test_a_hugging_face_token_stays_off_its_cdn(
    client: testclient.TestClient, sources: Sources
) -> None:
    _settings(client, civitai_key=_CIVITAI_KEY, hf_token=_HF_TOKEN)
    version = sources.add_hf(loras.lora("lora-sdxl"))

    _add(client, "hf", version)

    resolve = next(r for r in sources.requests if "/resolve/" in r.url.path)
    cdn = next(r for r in sources.requests if r.url.host == "cdn.test")
    assert resolve.headers["authorization"] == f"Bearer {_HF_TOKEN}"
    assert "authorization" not in cdn.headers


def test_settings_keep_keys_secret(client: testclient.TestClient) -> None:
    body = _settings(client, civitai_key=_CIVITAI_KEY, max_level="r")

    assert body["civitai_key"] is True and body["hf_token"] is False
    assert body["max_level"] == "r"
    assert _CIVITAI_KEY not in json.dumps(
        client.get("/library/settings").json()
    )
    assert _settings(client, civitai_key="")["civitai_key"] is False
    families = {f["id"]: f for f in body["families"]}
    assert families["sdxl"]["loras"] is True
    assert families["sdxl"]["models"] == [
        "Painter Xl",
        "Painter Small",
    ]
    assert families["sd3"]["loras"] is False and families["sd3"]["why_not"]


def test_settings_refuse_an_unknown_ceiling(
    client: testclient.TestClient,
) -> None:
    reply = client.patch("/library/settings", json={"max_level": "xxxx"})

    assert reply.status_code == 422


def test_hugging_face_search_and_import(
    client: testclient.TestClient, sources: Sources
) -> None:
    version = sources.add_hf(loras.lora("lora-sdxl"))

    page = client.get(
        "/library/search", params={"source": "hf", "family": "sdxl"}
    ).json()
    offer = client.get(f"/library/sources/hf/versions/{version}").json()
    done = _add(client, "hf", version)

    assert page["items"][0]["id"] == "nerijs--pixel-art-xl"
    # Too few to fill a page: Hugging Face's next page was asked for too,
    # and was its last.
    assert sources.requests[1].url.params["cursor"] == "abc"
    assert page["next"] is None
    assert sources.requests[0].url.params.get_list("filter") == [
        "lora",
        "base_model:adapter:stabilityai/stable-diffusion-xl-base-1.0",
    ]
    assert offer["file"] == "pixel-art-xl.safetensors"
    assert offer["trained_on"] == "stabilityai/stable-diffusion-xl-base-1.0"
    assert offer["trained_words"] == ["pixel art"]
    assert offer["license"]["spdx"] == "creativeml-openrail-m"
    assert (offer["downloads"], offer["likes"]) == (43970, 671)
    assert offer["updated_at"].startswith("2023-11-09")
    assert "cannot check what it depicts" in offer["unchecked"]
    assert done["status"] == "completed", done
    assert done["entry"].startswith("hf-")
    again = client.get(
        "/library/search", params={"source": "hf", "family": "sdxl"}
    ).json()
    assert again["items"][0]["added"] == done["entry"]
    # Another revision of the repository would be another entry.
    other = library.Library._entry_id(
        None, "hf", library.LibraryOffer(**{**offer, "version": "0" * 12})
    )
    assert other != done["entry"]


def test_hugging_face_search_in_the_order_asked(
    client: testclient.TestClient, sources: Sources
) -> None:
    page = client.get(
        "/library/search",
        params={
            "source": "hf",
            "sort": "updated",
            "tag": "pixel art",
            "creator": "nerijs",
        },
    ).json()

    sent = sources.requests[0].url.params
    assert sent["limit"] == "100"
    assert sent["sort"] == "lastModified"
    assert sent["author"] == "nerijs"
    assert sent.get_list("filter") == ["lora", "pixel art"]
    assert "likes" in sent.get_list("expand[]")
    card = page["items"][0]
    assert (card["downloads"], card["likes"]) == (43970, 671)


def test_a_file_civitai_gives_only_to_people_signed_in_needs_a_key(
    client: testclient.TestClient, sources: Sources
) -> None:
    version = sources.add_civitai(loras.lora("lora-sdxl"))
    sources.download_status = 401

    offer = client.get(f"/library/sources/civitai/versions/{version}").json()
    _settings(client, civitai_key=_CIVITAI_KEY)
    sources.requests.clear()
    keyed = client.get(f"/library/sources/civitai/versions/{version}").json()

    assert offer["refusal"]["code"] == "key_required"
    assert "Civitai API key" in offer["refusal"]["detail"]
    # With a key, nothing is asked of the download before an import.
    assert keyed["refusal"] is None
    assert not any("/download/" in r.url.path for r in sources.requests)


def test_the_probe_of_a_download_is_kept_a_while(
    client: testclient.TestClient, sources: Sources
) -> None:
    version = sources.add_civitai(loras.lora("lora-sdxl"))
    sources.download_status = 401

    for _ in range(3):
        offer = client.get(f"/library/sources/civitai/versions/{version}")
        assert offer.json()["refusal"]["code"] == "key_required"

    probes = [r for r in sources.requests if "/download/" in r.url.path]
    assert len(probes) == 1
    assert probes[0].headers["range"] == "bytes=0-0"
    assert "authorization" not in probes[0].headers


@pytest.mark.parametrize(
    ("status", "peer"),
    [
        # Forbidden is not "sign in": the import says what it is.
        (403, None),
        # An answer from this machine's network says nothing.
        (401, "10.0.0.2"),
    ],
)
def test_the_probe_refuses_only_civitais_own_401(
    client: testclient.TestClient,
    sources: Sources,
    network: conftest.FakeNetwork,
    status: int,
    peer: str | None,
) -> None:
    version = sources.add_civitai(loras.lora("lora-sdxl"))

    def download(request: httpx.Request) -> httpx.Response | None:
        if "/download/" in request.url.path:
            return httpx.Response(
                status,
                extensions={"network_stream": _Peer(peer)} if peer else {},
            )
        return sources(request)

    network.sources = download

    offer = client.get(f"/library/sources/civitai/versions/{version}").json()

    assert offer["refusal"] is None


def test_a_stalled_probe_refuses_nothing(
    client: testclient.TestClient,
    sources: Sources,
    network: conftest.FakeNetwork,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(library, "_PROBE_SECONDS", 0.05)
    version = sources.add_civitai(loras.lora("lora-sdxl"))

    async def stalled(request: httpx.Request) -> httpx.Response:
        if "/download/" in request.url.path:
            await asyncio.sleep(5)
        return sources(request)

    original = conftest.FakeNetwork.__call__

    async def routed(
        self: conftest.FakeNetwork, request: httpx.Request
    ) -> httpx.Response:
        if request.url.host == "civitai.com":
            return await stalled(request)
        return await original(self, request)

    del network
    monkeypatch.setattr(conftest.FakeNetwork, "__call__", routed)

    offer = client.get(f"/library/sources/civitai/versions/{version}").json()

    assert offer["refusal"] is None


def test_a_gated_repository_needs_a_token(
    client: testclient.TestClient, sources: Sources
) -> None:
    version = sources.add_hf(b"x", gated="auto")

    offer = client.get(f"/library/sources/hf/versions/{version}").json()

    assert offer["refusal"]["code"] == "key_required"


@pytest.mark.parametrize(
    ("size", "read"),
    [
        ((4096, 4096), True),
        ((4097, 4096), False),
        ((4096 * 4096 + 1, 1), False),
    ],
)
def test_a_thumbnail_past_the_pixel_cap_is_not_decoded(
    size: tuple[int, int], read: bool
) -> None:
    picture = io.BytesIO()
    Image.new("1", size).save(picture, "PNG")

    if read:
        assert library._encode(picture.getvalue(), blur=False)
    else:
        with pytest.raises(problems.ProblemError) as refused:
            library._encode(picture.getvalue(), blur=False)
        assert refused.value.problem.code == "thumbnail_unreadable"


def test_thumbnails_are_reencoded_and_blurred_unless_pg(
    client: testclient.TestClient, sources: Sources
) -> None:
    del sources
    card = client.get("/library/search").json()["items"][0]

    reply = client.get(f"/library/thumbnails/{card['thumbnail']}")

    assert reply.status_code == 200
    assert reply.headers["content-type"] == "image/webp"
    sharp = Image.open(io.BytesIO(reply.content))
    assert sharp.format == "WEBP"
    assert sharp.convert("L").getpixel((4, 16)) < 32
    assert client.get(f"/library/thumbnails/{'0' * 32}").status_code == 404


def test_a_stalled_picture_gives_up_its_place(
    client: testclient.TestClient,
    sources: Sources,
    network: conftest.FakeNetwork,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(library, "_FETCH_SECONDS", 0.1)
    cards = [
        card
        for card in client.get(
            "/library/search", params={"family": "sdxl"}
        ).json()["items"]
        if card["thumbnail"]
    ]

    async def never() -> AsyncIterator[bytes]:
        await asyncio.sleep(3600)
        yield b""

    def stalled(request: httpx.Request) -> httpx.Response | None:
        if request.url.host == "image.civitai.com":
            return httpx.Response(200, content=never())
        return sources(request)

    network.sources = stalled
    # More stalled pictures than there are places: each gives up in time.
    replies = [
        client.get(f"/library/thumbnails/{cards[0]['thumbnail']}")
        for _ in range(library._FETCHES + 1)
    ]
    network.sources = sources
    after = client.get(f"/library/thumbnails/{cards[0]['thumbnail']}")

    assert {reply.json()["code"] for reply in replies} == {"source_error"}
    assert after.status_code == 200


def test_a_picture_not_rated_yet_counts_as_r(
    client: testclient.TestClient, sources: Sources
) -> None:
    _settings(client, max_level="r")
    for model in sources.search["items"]:
        model["modelVersions"][0]["images"][0]["nsfwLevel"] = 0

    card = client.get("/library/search").json()["items"][0]
    _settings(client, max_level="pg13")
    hidden = client.get(f"/library/thumbnails/{card['thumbnail']}")

    assert card["blurred"] is True
    assert hidden.status_code == 404


def test_a_picture_past_pg_comes_blurred_until_revealed(
    client: testclient.TestClient, sources: Sources
) -> None:
    _settings(client, max_level="r")
    for model in sources.search["items"]:
        model["modelVersions"][0]["images"][0]["nsfwLevel"] = 4

    card = client.get("/library/search").json()["items"][0]
    path = f"/library/thumbnails/{card['thumbnail']}"
    reply = client.get(path)
    revealed = client.get(path, params={"reveal": True})
    _settings(client, max_level="pg13")
    lowered = client.get(path, params={"reveal": True})

    assert card["blurred"] is True
    picture = Image.open(io.BytesIO(reply.content)).convert("L")
    assert picture.getpixel((4, 16)) > 32
    sharp = Image.open(io.BytesIO(revealed.content)).convert("L")
    assert sharp.getpixel((4, 16)) < 32
    assert lowered.status_code == 404


def test_an_entry_in_use_is_not_deleted(
    client: testclient.TestClient, sources: Sources, data_dir: pathlib.Path
) -> None:
    content = loras.lora("lora-sdxl")
    version = sources.add_civitai(content)
    _add(client, "civitai", version)
    entry = f"civitai-{version}"
    instance = data_dir / "loras" / "instance-1"
    instance.mkdir(parents=True)
    (instance / f"{entry}.safetensors").write_bytes(b"")

    busy = client.delete(f"/library/entries/{entry}")
    (instance / f"{entry}.safetensors").unlink()
    done = client.delete(f"/library/entries/{entry}")

    assert busy.status_code == 409 and busy.json()["code"] == "in_use"
    assert done.status_code == 204
    assert client.get("/library/entries").json() == []
    sha256 = hashlib.sha256(content).hexdigest()
    assert not (data_dir / "blobs" / "sha256" / sha256).exists()
    missing = client.delete(f"/library/entries/{entry}")
    assert missing.json()["code"] == "entry_not_found"


def test_an_entry_held_by_a_waiting_request_is_not_deleted(
    client: testclient.TestClient, sources: Sources
) -> None:
    version = sources.add_civitai(loras.lora("lora-sdxl"))
    _add(client, "civitai", version)
    entry = f"civitai-{version}"
    library = client.app.state.runtime.library

    with library.hold([entry, entry]):
        busy = client.delete(f"/library/entries/{entry}")
    done = client.delete(f"/library/entries/{entry}")

    assert busy.json()["code"] == "in_use"
    assert done.status_code == 204


def test_a_file_another_import_is_downloading_is_refused(
    client: testclient.TestClient, sources: Sources
) -> None:
    content = loras.lora("lora-sdxl")
    version = sources.add_civitai(content)
    library = client.app.state.runtime.library
    library._importing["other"] = hashlib.sha256(content).hexdigest()

    reply = client.post(
        "/library/imports", json={"source": "civitai", "id": version}
    )

    assert reply.status_code == 409
    assert reply.json()["code"] == "import_running"


def test_reclaiming_storage_keeps_the_librarys_files(
    client: testclient.TestClient, sources: Sources, data_dir: pathlib.Path
) -> None:
    content = loras.lora("lora-sdxl")
    _add(client, "civitai", sources.add_civitai(content))

    client.post("/storage/reclaim")

    sha256 = hashlib.sha256(content).hexdigest()
    assert (data_dir / "blobs" / "sha256" / sha256).exists()


def _draw(client: testclient.TestClient, **change: object) -> httpx.Response:
    return client.post(
        "/v1/images/generations",
        json={"model": "image.default", "prompt": "a fox", **change},
    )


def _ready(client: testclient.TestClient, variant: str) -> None:
    assert conftest.download(client, variant)["status"] == "completed"
    client.put("/roles/image.default", json={"variant": variant})


def test_a_picture_is_drawn_with_library_loras(
    client: testclient.TestClient,
    sources: Sources,
    engine: conftest.FakeEngine,
    data_dir: pathlib.Path,
) -> None:
    content = loras.lora("lora-sdxl")
    entry = _add(client, "civitai", sources.add_civitai(content))["entry"]
    _ready(client, "painter-xl-f16")

    reply = _draw(client, loras=[{"id": entry, "strength": 0.7}])

    assert reply.status_code == 200, reply.text
    assert reply.json()["loras"] == [{"id": entry, "strength": 0.7}]
    sha256 = hashlib.sha256(content).hexdigest()
    assert engine.generations[0]["inputs"].loras == (
        sdcpp.Lora(
            f"{entry}.safetensors",
            data_dir / "blobs" / "sha256" / sha256,
            0.7,
            merged=True,
        ),
    )


def test_other_merged_loras_restart_the_painter_and_say_why(
    client: testclient.TestClient,
    sources: Sources,
    engine: conftest.FakeEngine,
) -> None:
    entry = _add(
        client, "civitai", sources.add_civitai(loras.lora("lora-sdxl"))
    )["entry"]
    _ready(client, "painter-xl-f16")

    def codes(reply: httpx.Response) -> list[str]:
        assert reply.status_code == 200, reply.text
        return [note["code"] for note in reply.json()["notes"]]

    codes(_draw(client))
    first = codes(_draw(client, loras=[{"id": entry, "strength": 1.0}]))
    again = codes(_draw(client, loras=[{"id": entry, "strength": 1.0}]))
    plain = codes(_draw(client))
    other = codes(_draw(client, loras=[{"id": entry, "strength": 0.5}]))

    # Started without LoRAs, it took 1.0 in place, then restarted for
    # 0.5; the picture without LoRAs ran beside the merged copy its engine
    # already held.
    assert len(engine.spawned) == 2
    assert (first, again, plain, other) == ([], [], [], ["restarted"])


def test_a_restart_for_a_request_on_fewer_devices_is_still_its_own() -> None:
    gpu = ledger.Placement("cuda:0", ledger.Need(4000, 2000))
    cpu = ledger.Placement("cpu", ledger.Need(4000, 4000))
    plain = ledger.LoadSpec("m", "sdcpp", (gpu, cpu), 300)
    lora = sdcpp.Lora("a.safetensors", pathlib.Path("a"), 1.0, True)
    asked = sdcpp.for_loras(plain, (lora,), 100, 500)
    other = sdcpp.for_loras(
        plain, (dataclasses.replace(lora, multiplier=0.5),), 100, 500
    )

    def on(spec: ledger.LoadSpec) -> ledger.Instance:
        # Failed on the GPU, it runs on the CPU alone.
        spec = dataclasses.replace(spec, placements=spec.placements[1:])
        return ledger.Instance(spec, spec.placements[0])

    # Its `restarted` note is its own, not another picture's.
    assert inference._same_ask(on(asked), asked)
    assert not inference._same_ask(on(other), asked)


def test_a_picture_waiting_on_a_restart_for_other_loras_is_not_told_why(
    client: testclient.TestClient,
    sources: Sources,
    engine: conftest.FakeEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = _add(
        client, "civitai", sources.add_civitai(loras.lora("lora-sdxl"))
    )["entry"]
    _ready(client, "painter-xl-f16")
    assert _draw(client, loras=[{"id": entry}]).status_code == 200
    scheduler = client.app.state.runtime.scheduler
    asked = []
    acquire = scheduler.acquire

    async def spy(spec: object) -> object:
        asked.append(spec)
        return await acquire(spec)

    monkeypatch.setattr(scheduler, "acquire", spy)
    engine.loading = threading.Event()
    replies = {}

    def draw(tag: str, **change: object) -> None:
        replies[tag] = _draw(client, **change)

    threads = [
        threading.Thread(
            target=draw,
            args=("loras",),
            kwargs={"loras": [{"id": entry, "strength": 0.5}]},
        ),
        threading.Thread(target=draw, args=("plain",)),
    ]
    try:
        # The second asks while the first restarts the painter.
        for count, thread in enumerate(threads, 1):
            thread.start()
            for _ in range(500):
                if len(asked) == count:
                    break
                time.sleep(0.01)
        assert len(asked) == 2
        assert [i["state"] for i in client.get("/loaded").json()] == ["loading"]
    finally:
        engine.loading.set()
        for thread in threads:
            thread.join()

    codes = {
        tag: [note["code"] for note in reply.json()["notes"]]
        for tag, reply in replies.items()
    }
    # The restart was for the other picture's LoRAs, not for this one.
    assert codes == {"loras": ["restarted"], "plain": []}


def test_a_streamed_picture_names_its_loras(
    client: testclient.TestClient, sources: Sources
) -> None:
    content = loras.lora("lora-sdxl")
    entry = _add(client, "civitai", sources.add_civitai(content))["entry"]
    _ready(client, "painter-xl-f16")

    reply = _draw(client, loras=[{"id": entry, "strength": 0.7}], stream=True)

    assert reply.status_code == 200, reply.text
    events = [
        json.loads(line.removeprefix("data: "))
        for line in reply.text.splitlines()
        if line.startswith("data: {")
    ]
    assert events[-1]["type"] == "image_generation.completed"
    assert events[-1]["loras"] == [{"id": entry, "strength": 0.7}]


def test_a_lora_is_priced_into_the_load(
    client: testclient.TestClient,
    sources: Sources,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    content = loras.lora("lora-sdxl")
    entry = _add(client, "civitai", sources.add_civitai(content))["entry"]
    _ready(client, "painter-xl-f16")
    priced = []
    for_loras = sdcpp.for_loras

    def spy(
        spec: object,
        found: tuple[sdcpp.Lora, ...],
        file_mb: int,
        beside_mb: int,
    ) -> object:
        priced.append((file_mb, beside_mb, [lora.merged for lora in found]))
        return for_loras(spec, found, file_mb, beside_mb)

    monkeypatch.setattr(sdcpp, "for_loras", spy)

    _draw(client, loras=[{"id": entry}])

    # Merged: its file, and the base's layers it changes (one element
    # each here).
    assert priced == [(-(-len(content) // 2**20), 1, [True])]


def test_a_lora_applied_at_runtime_is_priced_at_its_file_and_margin(
    client: testclient.TestClient,
    sources: Sources,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    content = loras.lora("lora-sdxl")
    entry = _add(client, "civitai", sources.add_civitai(content))["entry"]
    _ready(client, "painter-xl-f16")
    priced = []
    for_loras = sdcpp.for_loras

    def spy(
        spec: object,
        found: tuple[sdcpp.Lora, ...],
        file_mb: int,
        beside_mb: int,
    ) -> object:
        priced.append((file_mb, beside_mb, [lora.merged for lora in found]))
        return for_loras(spec, found, file_mb, beside_mb)

    monkeypatch.setattr(sdcpp, "for_loras", spy)
    # As if the model were quantized, as klein's q4_0 is.
    monkeypatch.setattr(tensors, "quantized", lambda tensor: True)

    _draw(client, loras=[{"id": entry}])

    assert priced == [
        (-(-len(content) // 2**20), sdcpp.RUNTIME_LORA_MB, [False])
    ]


def test_loras_no_device_can_hold_are_refused_naming_them(
    client: testclient.TestClient,
    sources: Sources,
    engine: conftest.FakeEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = _add(
        client, "civitai", sources.add_civitai(loras.lora("lora-sdxl"))
    )["entry"]
    name = client.get("/library/entries").json()[0]["name"]
    _ready(client, "painter-xl-f16")
    for_loras = sdcpp.for_loras

    def heavy(
        spec: object,
        found: tuple[sdcpp.Lora, ...],
        file_mb: int,
        beside_mb: int,
    ) -> object:
        # As if it changed a terabyte of weights: no RAM holds that.
        return for_loras(spec, found, file_mb, beside_mb + 2**20)

    monkeypatch.setattr(sdcpp, "for_loras", heavy)

    reply = _draw(client, loras=[{"id": entry}])

    assert reply.status_code == 503
    assert reply.json()["code"] == "insufficient_memory"
    detail = reply.json()["detail"]
    assert detail.startswith(f"Painter Xl cannot draw with {name}: ")
    assert detail.endswith(" Draw with fewer LoRAs.")
    assert not engine.spawned
    # Without them, it draws.
    assert _draw(client).status_code == 200


def test_a_lora_is_held_from_deletion_while_its_request_waits(
    client: testclient.TestClient,
    sources: Sources,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = _add(
        client, "civitai", sources.add_civitai(loras.lora("lora-sdxl"))
    )["entry"]
    _ready(client, "painter-xl-f16")
    rt = client.app.state.runtime
    waiting = []

    @contextlib.asynccontextmanager
    async def acquire(*args: object, **kwargs: object) -> object:
        del args, kwargs  # Unused.
        try:
            await rt.library.delete(entry, set())
        except problems.ProblemError as error:
            waiting.append(error.problem.code)
        raise problems.ProblemError(503, "insufficient_memory", "No", "No.")
        yield

    monkeypatch.setattr(rt, "acquire", acquire)

    reply = _draw(client, loras=[{"id": entry}])

    assert reply.status_code == 503
    assert waiting == ["in_use"]
    assert not rt.library.in_use(entry)


def test_a_lora_is_held_from_deletion_while_its_pictures_are_fitted(
    client: testclient.TestClient,
    sources: Sources,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = _add(
        client, "civitai", sources.add_civitai(loras.lora("lora-sdxl"))
    )["entry"]
    _ready(client, "painter-xl-f16")
    rt = client.app.state.runtime
    refused = []
    fit_pictures = inference.fit_pictures

    def deleting(*args: object) -> object:
        # An admin deletes it as the request's pictures decode.
        # Pictures decode in a thread, which has no event loop of its own.
        try:
            asyncio.run(rt.library.delete(entry, set()))
        except problems.ProblemError as error:
            refused.append(error.problem.code)
        return fit_pictures(*args)

    monkeypatch.setattr(inference, "fit_pictures", deleting)

    reply = _draw(client, loras=[{"id": entry}])

    assert reply.status_code == 200, reply.text
    assert refused == ["in_use"]
    assert not rt.library.in_use(entry)


def test_a_lora_for_another_model_is_refused_before_anything_loads(
    client: testclient.TestClient,
    sources: Sources,
    engine: conftest.FakeEngine,
) -> None:
    sdxl = _add(
        client, "civitai", sources.add_civitai(loras.lora("lora-sdxl"))
    )["entry"]
    # Claims SDXL, but has a pruned SD 1.5's layers.
    _ready(client, "painter-small-f16")

    misses = _draw(client, loras=[{"id": sdxl}])
    unknown = _draw(client, loras=[{"id": "civitai-404"}])

    assert misses.status_code == 400
    assert misses.json()["code"] == "lora_incompatible"
    assert "Painter Small does not have" in misses.json()["detail"]
    assert unknown.json()["code"] == "lora_not_found"
    assert not engine.spawned


def test_a_model_without_a_lora_family_takes_none(
    client: testclient.TestClient, sources: Sources
) -> None:
    entry = _add(
        client, "civitai", sources.add_civitai(loras.lora("lora-sdxl"))
    )["entry"]
    _ready(client, "painter-q4")

    reply = _draw(client, loras=[{"id": entry}])

    assert reply.json()["code"] == "lora_unsupported"
    assert "cannot yet check" in reply.json()["detail"]


def test_lora_tags_in_a_prompt_are_left_out_and_noted(
    client: testclient.TestClient, engine: conftest.FakeEngine
) -> None:
    _ready(client, "painter-q4")

    reply = _draw(
        client,
        prompt="a fox <lora:detail:0.8>, <LORA:x:1>",
        negative_prompt="blur <lora:y:1>",
        cfg_scale=2,
    )

    assert reply.status_code == 200, reply.text
    assert engine.generations[0]["prompt"] == "a fox ,"
    assert engine.generations[0]["inputs"].negative_prompt == "blur "
    assert "lora_tag_ignored" in [n["code"] for n in reply.json()["notes"]]


def test_a_lora_tag_that_stripping_another_forms_is_left_out() -> None:
    body = schemas.ImagesIn(
        model="image.default", prompt="a fox <lo<lora:a:1>ra:b:1>"
    )

    stripped, found = inference.strip_lora_tags(body)

    assert (stripped.prompt, found) == ("a fox", True)


def test_a_lora_is_named_once(client: testclient.TestClient) -> None:
    reply = _draw(client, loras=[{"id": "a"}, {"id": "a", "strength": 2}])

    assert reply.status_code == 422


def _graph(lora: str) -> dict:
    def link(node: str, output: str) -> dict:
        return {"from": node, "output": output}

    return {
        "model": "image.default",
        "nodes": {
            "ckpt": {"type": "sd.load_checkpoint"},
            "lora": {
                "type": "sd.load_lora",
                "inputs": {
                    "model": link("ckpt", "model"),
                    "clip": link("ckpt", "clip"),
                    "lora_name": lora,
                },
            },
            "pos": {
                "type": "sd.encode_prompt",
                "inputs": {"clip": link("lora", "clip"), "text": "a fox"},
            },
            "neg": {
                "type": "sd.encode_prompt",
                "inputs": {"clip": link("lora", "clip")},
            },
            "empty": {"type": "sd.empty_latent"},
            "k": {
                "type": "sd.sampler",
                "inputs": {
                    "model": link("lora", "model"),
                    "positive": link("pos", "conditioning"),
                    "negative": link("neg", "conditioning"),
                    "latent_image": link("empty", "latent"),
                },
            },
            "decode": {
                "type": "sd.vae_decode",
                "inputs": {
                    "samples": link("k", "latent"),
                    "vae": link("ckpt", "vae"),
                },
            },
        },
    }


def test_a_graph_draws_with_its_load_lora(
    client: testclient.TestClient,
    sources: Sources,
    engine: conftest.FakeEngine,
) -> None:
    entry = _add(
        client, "civitai", sources.add_civitai(loras.lora("lora-sdxl"))
    )["entry"]
    _ready(client, "painter-xl-f16")

    reply = client.post("/v1/images/graph", json=_graph(entry))

    assert reply.status_code == 200, reply.text
    assert reply.json()["loras"] == [{"id": entry, "strength": 1.0}]
    assert engine.generations[0]["inputs"].loras[0].multiplier == 1.0


def test_a_graphs_lora_for_another_model_is_refused_on_its_node(
    client: testclient.TestClient, sources: Sources
) -> None:
    entry = _add(
        client, "civitai", sources.add_civitai(loras.lora("lora-sdxl"))
    )["entry"]
    _ready(client, "painter-small-f16")

    reply = client.post("/v1/images/graph", json=_graph(entry))

    assert reply.status_code == 400
    assert (reply.json()["code"], reply.json()["node"]) == (
        "lora_incompatible",
        "lora",
    )


# Checkpoints.


def _checkpoint(
    sources: Sources,
    fixture: str = "checkpoint-sdxl",
    *,
    model: dict | None = None,
    file: dict | None = None,
    **version: object,
) -> str:
    """Serves a recorded checkpoint as a Civitai Illustrious version."""
    found = sources.add_civitai(
        loras.checkpoint(fixture),
        model={"type": "Checkpoint", **(model or {})},
        **{"baseModel": "Illustrious", "baseModelType": "Standard", **version},
    )
    sources.versions[int(found)]["files"][0].update(file or {})
    return found


def _checkpoint_page(sources: Sources) -> None:
    """Makes Civitai's search answer with checkpoints of every sort."""
    page = copy.deepcopy(sources.search)
    shapes = [
        ("Illustrious", "Standard", "Model", "SafeTensor"),
        ("SDXL 1.0", "Inpainting", "Model", "SafeTensor"),
        ("Pony", "Standard", "Diffusion Model", "SafeTensor"),
        ("SD 1.5", "Standard", "Model", "PickleTensor"),
    ]
    for item, (base, built, kind, form) in zip(
        page["items"], shapes, strict=True
    ):
        item.update(type="Checkpoint", nsfwLevel=1)
        version = item["modelVersions"][0]
        version.update(baseModel=base, baseModelType=built)
        version["files"][0].update(type=kind, metadata={"format": form})
    sources.search = page


def test_a_checkpoint_search_asks_civitai_for_checkpoints(
    client: testclient.TestClient, sources: Sources
) -> None:
    _checkpoint_page(sources)

    reply = client.get("/library/search", params={"kind": "checkpoint"})

    assert reply.status_code == 200, reply.text
    # Only the whole, SafeTensors one that draws from a prompt.
    assert [(c["kind"], c["family"]) for c in reply.json()["items"]] == [
        ("checkpoint", "sdxl")
    ]
    sent = sources.requests[0].url.params
    assert sent.get_list("types") == ["Checkpoint"]
    assert "Illustrious" in sent.get_list("baseModels")
    assert "SD 1.5" in sent.get_list("baseModels")
    assert "Flux.1 D" not in sent.get_list("baseModels")


@pytest.mark.parametrize(
    ("params", "code"),
    [
        ({"source": "hf"}, "filter_unsupported"),
        ({"lora_type": "locon"}, "filter_unsupported"),
        ({"family": "flux1"}, "family_unsupported"),
    ],
)
def test_a_checkpoint_search_bloom_cannot_answer_is_refused(
    client: testclient.TestClient,
    sources: Sources,
    params: dict,
    code: str,
) -> None:
    reply = client.get(
        "/library/search", params={"kind": "checkpoint", **params}
    )

    assert reply.status_code == 400
    assert reply.json()["code"] == code
    assert not sources.requests


def test_a_checkpoint_offer_says_how_it_draws_and_what_it_costs(
    client: testclient.TestClient, sources: Sources
) -> None:
    found = _checkpoint(sources)

    offer = client.get(f"/library/sources/civitai/versions/{found}").json()

    assert offer["refusal"] is None
    assert (offer["kind"], offer["family"]) == ("checkpoint", "sdxl")
    assert offer["trained_on"] == "Illustrious"
    assert (offer["image"]["size"], offer["image"]["steps"]) == (1024, 25)
    # The shared VAE downloads beside it, and counts against the disk.
    assert offer["vae_bytes"] == len(_VAE_BYTES)
    assert offer["disk_free_after_bytes"] == (
        offer["disk_free_bytes"] - offer["bytes"] - len(_VAE_BYTES)
    )


def test_a_pruned_checkpoint_is_added_from_its_primary_file(
    client: testclient.TestClient, sources: Sources
) -> None:
    # Older versions on Civitai call their primary file "Pruned Model".
    found = _checkpoint(sources, file={"type": "Pruned Model"})
    _checkpoint_page(sources)
    sources.search["items"][0]["modelVersions"][0]["files"][0]["type"] = (
        "Pruned Model"
    )

    offer = client.get(f"/library/sources/civitai/versions/{found}").json()
    done = _add(client, "civitai", found)
    found_by_search = client.get(
        "/library/search", params={"kind": "checkpoint"}
    )

    assert offer["refusal"] is None
    assert offer["bytes"] == len(loras.checkpoint("checkpoint-sdxl"))
    assert done["status"] == "completed", done
    assert len(found_by_search.json()["items"]) == 1


def test_a_distilled_checkpoint_offer_starts_at_few_steps(
    client: testclient.TestClient, sources: Sources
) -> None:
    found = _checkpoint(sources, baseModel="SDXL Lightning")

    offer = client.get(f"/library/sources/civitai/versions/{found}").json()

    assert (offer["image"]["steps"], offer["image"]["cfg_scale"]) == (8, 2)


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"file": {"metadata": {"format": "PickleTensor"}}}, "unsafe_format"),
        ({"file": {"virusScanResult": "Danger"}}, "scan_failed"),
        ({"file": {"metadata": {"format": "GGUF"}}}, "checkpoint_unsupported"),
        ({"file": {"type": "Diffusion Model"}}, "checkpoint_unsupported"),
        ({"baseModelType": "Inpainting"}, "checkpoint_unsupported"),
        ({"baseModelType": "Refiner"}, "checkpoint_unsupported"),
        ({"baseModel": "Flux.1 D"}, "family_unsupported"),
        ({"baseModel": "Anima"}, "family_unsupported"),
        # The test catalog has no SD 1.5 model to start its memory from.
        ({"baseModel": "SD 1.5"}, "family_unmeasured"),
        ({"model": {"poi": True}}, "real_person"),
        ({"model": {"nsfwLevel": 8}}, "too_mature"),
        ({"model": {"minor": True, "nsfwLevel": 4}}, "minor_mature"),
    ],
)
def test_a_checkpoint_bloom_will_not_add_is_refused(
    client: testclient.TestClient,
    sources: Sources,
    change: dict,
    code: str,
) -> None:
    found = _checkpoint(sources, **change)

    offer = client.get(f"/library/sources/civitai/versions/{found}").json()
    reply = client.post(
        "/library/imports", json={"source": "civitai", "id": found}
    )

    assert offer["refusal"]["code"] == code
    assert reply.status_code == 409
    assert reply.json()["code"] == code
    if code == "family_unsupported":
        assert "checkpoint" in offer["refusal"]["detail"]


def test_an_added_checkpoint_is_a_catalog_model_with_the_shared_vae(
    client: testclient.TestClient, sources: Sources
) -> None:
    done = _add(client, "civitai", _checkpoint(sources))

    assert done["status"] == "completed", done
    assert done["kind"] == "checkpoint"
    entry_id = done["entry"]
    entry = client.get("/library/entries").json()[0]
    assert (entry["kind"], entry["family"]) == ("checkpoint", "sdxl")
    assert entry["own_vae"] is False
    model = next(
        m
        for m in client.get("/catalog").json()["models"]
        if m["id"] == entry_id
    )
    assert model["origin"]["source"] == "civitai"
    assert model["origin"]["entry"] == entry_id
    assert (model["logo"], model["family"]) == ("civitai", "sdxl")
    variant = model["variants"][0]
    assert variant["downloaded"] is True
    assert [f["component"] for f in variant["source"]["files"]] == [
        "model",
        "vae",
    ]
    # Never measured: the painter's overhead (none), and its least, 2,000,
    # held to the whole want of a file far smaller than the painter's.
    memory = variant["memory"]
    assert memory["overhead_mb"] == 0
    assert memory["min_mb"] == memory["weights_mb"]
    assert variant["memory"]["one_piece"] is False


def test_a_checkpoint_may_draw_with_its_own_vae(
    client: testclient.TestClient, sources: Sources
) -> None:
    reply = client.post(
        "/library/imports",
        json={"source": "civitai", "id": _checkpoint(sources), "own_vae": True},
    )
    done = _wait(client, reply.json()["id"])

    assert done["status"] == "completed", done
    assert done["bytes_total"] == len(loras.checkpoint("checkpoint-sdxl"))
    model = next(
        m
        for m in client.get("/catalog").json()["models"]
        if m["id"] == done["entry"]
    )
    files = model["variants"][0]["source"]["files"]
    assert [f["component"] for f in files] == ["model"]


@pytest.mark.parametrize(
    ("fixture", "code"),
    [
        ("checkpoint-sd1-inpainting", "checkpoint_unsupported"),
        ("checkpoint-sdxl-vpred", "checkpoint_unsupported"),
        ("checkpoint-sdxl-refiner", "checkpoint_unsupported"),
        # Its page says Illustrious; its layers are SD 1.5's, and the test
        # catalog has no SD 1.5 model.
        ("checkpoint-sd1", "family_unmeasured"),
        ("lora-sdxl", "checkpoint_unrecognized"),
    ],
)
def test_an_import_trusts_a_checkpoints_layers(
    client: testclient.TestClient,
    sources: Sources,
    data_dir: pathlib.Path,
    fixture: str,
    code: str,
) -> None:
    content = (
        loras.lora(fixture)
        if fixture.startswith("lora")
        else loras.checkpoint(fixture)
    )
    found = sources.add_civitai(
        content,
        model={"type": "Checkpoint"},
        baseModel="Illustrious",
        baseModelType="Standard",
    )

    done = _add(client, "civitai", found)

    assert done["status"] == "failed"
    assert done["error"]["code"] == code
    assert "Its page says Illustrious" in done["error"]["detail"] or (
        code == "family_unmeasured"
    )
    assert not client.get("/library/entries").json()
    blob = data_dir / "blobs" / "sha256" / hashlib.sha256(content).hexdigest()
    assert not blob.exists()


def test_a_checkpoint_in_use_is_not_deleted(
    client: testclient.TestClient, sources: Sources, data_dir: pathlib.Path
) -> None:
    entry_id = _add(client, "civitai", _checkpoint(sources))["entry"]
    bound = client.put("/roles/image.default", json={"variant": entry_id})
    assert bound.status_code == 200, bound.text

    refused = client.delete(f"/library/entries/{entry_id}")
    by_storage = client.delete(f"/storage/{entry_id}")
    client.put("/roles/image.default", json={"variant": "painter-q4"})
    deleted = client.delete(f"/library/entries/{entry_id}")

    assert refused.status_code == 409
    assert refused.json()["code"] == "in_use"
    assert "image.default" in refused.json()["detail"]
    assert by_storage.status_code == 409
    assert deleted.status_code == 204
    assert entry_id not in {
        m["id"] for m in client.get("/catalog").json()["models"]
    }
    blob = data_dir / "blobs" / "sha256"
    checkpoint_sha = hashlib.sha256(
        loras.checkpoint("checkpoint-sdxl")
    ).hexdigest()
    assert not (blob / checkpoint_sha).exists()
    # The shared VAE is the catalog's; it stays.
    assert (blob / _VAE["sha256"]).exists()


def test_a_checkpoint_deleted_from_storage_leaves_the_library(
    client: testclient.TestClient, sources: Sources
) -> None:
    entry_id = _add(client, "civitai", _checkpoint(sources))["entry"]

    reply = client.delete(f"/storage/{entry_id}")

    assert reply.status_code == 200, reply.text
    assert reply.json()["freed_bytes"] == len(
        loras.checkpoint("checkpoint-sdxl")
    )
    assert not client.get("/library/entries").json()


def test_a_checkpoints_file_is_never_downloaded_but_by_an_import(
    client: testclient.TestClient, sources: Sources, data_dir: pathlib.Path
) -> None:
    entry_id = _add(client, "civitai", _checkpoint(sources))["entry"]
    sha = hashlib.sha256(loras.checkpoint("checkpoint-sdxl")).hexdigest()
    (data_dir / "blobs" / "sha256" / sha).unlink()

    reply = client.post("/downloads", json={"variant": entry_id})

    assert reply.status_code == 409
    assert reply.json()["code"] == "entry_file_missing"


def test_a_checkpoint_comes_back_after_a_restart(
    client: testclient.TestClient, sources: Sources
) -> None:
    entry_id = _add(client, "civitai", _checkpoint(sources))["entry"]
    rt = client.app.state.runtime
    again = library.Library(
        rt.settings.data_dir,
        rt.catalog,
        rt.store,
        rt.state,
        rt.client,
        None,
        conftest.HF,
    )

    assert again.entries[entry_id].kind == "checkpoint"
    assert rt.catalog.models[entry_id].origin is not None


def test_a_checkpoint_learns_its_first_pictures_peak(
    client: testclient.TestClient, sources: Sources
) -> None:
    entry_id = _add(client, "civitai", _checkpoint(sources))["entry"]
    rt = client.app.state.runtime
    weights = rt.catalog.models[entry_id].variants[0].memory.weights_mb

    for held in (3000, 9000, 4000):
        assert rt.library.learning(entry_id)
        asyncio.run(rt.library.learn(entry_id, held))

    assert not rt.library.learning(entry_id)
    memory = rt.catalog.models[entry_id].variants[0].memory
    # The most it held, plus 10%.
    assert memory.weights_mb + memory.overhead_mb == 9900
    assert weights == memory.weights_mb


def test_a_checkpoint_is_measured_while_it_draws(
    client: testclient.TestClient,
    sources: Sources,
    engine: conftest.FakeEngine,
) -> None:
    entry_id = _add(client, "civitai", _checkpoint(sources))["entry"]
    client.put("/roles/image.default", json={"variant": entry_id})
    rt = client.app.state.runtime
    seen: list[str] = []
    rt.usage = lambda device, pids: (
        seen.append(device)
        or hardware.Usage(
            total_mb=12_288, used_mb=5000, held_mb=dict.fromkeys(pids, 5000)
        )
    )

    reply = _draw(client)

    assert reply.status_code == 200, reply.text
    assert seen and set(seen) == {"cuda:0"}
    assert rt.library.entries[entry_id].learned_mb == 5000
    assert rt.library.entries[entry_id].learned_pictures == 1
