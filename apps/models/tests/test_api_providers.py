"""Tests of cloud providers: setup, binding and proxied chat completions.

The provider is `conftest.FakeCloud`, an OpenAI-compatible server behind the
fake network; no real provider is ever called.
"""

import asyncio
import json
import logging
import pathlib

from fastapi import testclient
import httpx
import pydantic
import pytest

from app import providers
from app import state
from tests import conftest

_URL = "https://upstream.test/v1"
_KEY = conftest.UPSTREAM_KEY
_CHAT = {"messages": [{"role": "user", "content": "Hi"}]}
_TOOLS = [{"type": "function", "function": {"name": "f"}}]


@pytest.fixture(autouse=True)
def _fixed_urls(monkeypatch: pytest.MonkeyPatch) -> None:
    """Points every kind with an address of its own at the fake provider."""
    for kind in list(providers.BASE_URLS):
        monkeypatch.setitem(providers.BASE_URLS, kind, _URL)


def _add(
    client: testclient.TestClient,
    kind: str = "openai_compatible",
    **extra: object,
) -> dict:
    url = {"base_url": _URL} if kind == "openai_compatible" else {}
    response = client.post(
        "/providers",
        json={"kind": kind, **url, "api_key": _KEY, **extra},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _expose(
    client: testclient.TestClient,
    provider: str,
    features: list[str] | None = None,
) -> None:
    response = client.put(
        f"/providers/{provider}/models",
        json={
            "models": [
                {"model": "gpt-x", "name": "GPT X", "features": features or []}
            ]
        },
    )
    assert response.status_code == 200, response.text


def _bound(
    client: testclient.TestClient,
    kind: str = "openai_compatible",
    features: list[str] | None = None,
) -> str:
    provider = _add(client, kind)["provider"]["id"]
    _expose(client, provider, features)
    response = client.put(
        "/roles/notes.cloud", json={"variant": f"{provider}:gpt-x"}
    )
    assert response.status_code == 200, response.text
    return provider


def _sent(network: conftest.FakeNetwork) -> dict:
    return json.loads(network.requests[-1].content)


def test_adding_a_provider_lists_its_models_and_hides_the_key(
    client: testclient.TestClient, data_dir: pathlib.Path
) -> None:
    response = client.post(
        "/providers",
        json={"kind": "openai_compatible", "base_url": _URL, "api_key": _KEY},
    )

    body = response.json()
    assert response.status_code == 201
    assert body["provider"]["id"] == "your-server"
    assert body["provider"]["has_key"] is True
    assert body["provider"]["models"] == []
    assert [m["model"] for m in body["available"]] == ["gem-y", "gpt-x"]
    assert body["available"][1]["variant"] == "your-server:gpt-x"
    assert _KEY not in response.text
    assert _KEY not in client.get("/providers").text
    assert _KEY.encode() not in (data_dir / "state.sqlite3").read_bytes()


def test_a_refused_key_saves_nothing_and_is_not_echoed(
    client: testclient.TestClient,
) -> None:
    response = client.post(
        "/providers",
        json={"kind": "openai", "api_key": "sk-wrong-key"},
    )

    assert response.status_code == 502
    assert response.json()["code"] == "provider_key_rejected"
    assert "sk-wrong-key" not in response.text
    assert "[key]" in response.json()["detail"]
    assert client.get("/providers").json() == []


def test_plain_http_is_refused_on_the_internet(
    client: testclient.TestClient,
) -> None:
    response = client.post(
        "/providers",
        json={"kind": "openai_compatible", "base_url": "http://8.8.8.8/v1"},
    )

    assert response.status_code == 400
    assert response.json()["code"] == "provider_url_invalid"


def test_plain_http_is_allowed_on_this_machine_and_marked_private(
    client: testclient.TestClient,
) -> None:
    response = client.post(
        "/providers",
        json={
            "kind": "openai_compatible",
            "name": "Ollama",
            "base_url": "http://127.0.0.1:11434/v1/",
        },
    )

    assert response.status_code == 201
    provider = response.json()["provider"]
    assert (provider["id"], provider["private"]) == ("ollama", True)
    assert provider["base_url"] == "http://127.0.0.1:11434/v1"
    assert provider["has_key"] is False


def test_an_unreachable_provider_is_a_problem(
    client: testclient.TestClient,
) -> None:
    response = client.post(
        "/providers",
        json={"kind": "openai_compatible", "base_url": "https://down.test/v1"},
    )

    assert response.status_code == 502
    assert response.json()["code"] == "provider_unreachable"


def test_a_key_needs_the_secret_key(client: testclient.TestClient) -> None:
    client.app.state.runtime.settings.secret_key = None

    response = client.post(
        "/providers",
        json={"kind": "openai_compatible", "base_url": _URL, "api_key": _KEY},
    )

    assert response.status_code == 409
    assert response.json()["code"] == "secret_key_missing"


def test_openrouter_checks_its_key_before_listing(
    client: testclient.TestClient, network: conftest.FakeNetwork
) -> None:
    _add(client, "openrouter")

    paths = [request.url.path for request in network.requests]
    assert paths == ["/v1/key", "/v1/models"]


def test_only_an_admins_binding_uses_a_remote_model(
    client: testclient.TestClient,
) -> None:
    provider = _add(client)["provider"]["id"]
    _expose(client, provider)

    auto = client.put(
        "/roles/notes.cloud",
        json={"variant": f"{provider}:gpt-x", "origin": "auto"},
    )
    unknown = client.put(
        "/roles/notes.cloud", json={"variant": f"{provider}:nope"}
    )
    bound = client.put(
        "/roles/notes.cloud", json={"variant": f"{provider}:gpt-x"}
    )

    assert auto.json()["code"] == "remote_needs_admin"
    assert unknown.status_code == 404
    role = bound.json()
    assert role["capability"] == "chat"
    assert role["binding"]["remote"]["provider_name"] == "Your server"
    assert role["plan"]["remote"]["host"] == "upstream.test"
    assert role["plan"]["engine"] is None


def test_a_system_role_of_another_capability_refuses_a_remote_model(
    client: testclient.TestClient,
) -> None:
    provider = _add(client)["provider"]["id"]
    _expose(client, provider)

    response = client.put(
        "/roles/embed.default", json={"variant": f"{provider}:gpt-x"}
    )

    assert response.json()["code"] == "capability_mismatch"


def test_chat_forwards_only_allowed_fields(
    client: testclient.TestClient, network: conftest.FakeNetwork
) -> None:
    _bound(client)

    response = client.post(
        "/v1/chat/completions",
        json={
            **_CHAT,
            "model": "notes.cloud",
            "temperature": 0.2,
            "top_k": 20,
            "store": True,
            "plugins": [{"id": "web"}],
            "user": "ada",
            "metadata": {"a": 1},
            "thinking": True,
        },
    )

    assert response.status_code == 200
    sent = _sent(network)
    assert sent == {
        **_CHAT,
        "model": "gpt-x",
        "stream": False,
        "temperature": 0.2,
        "top_k": 20,
    }
    assert network.requests[-1].headers["authorization"] == f"Bearer {_KEY}"


def test_chat_answer_carries_usage_and_names_reasoning(
    client: testclient.TestClient,
) -> None:
    _bound(client)

    body = client.post(
        "/v1/chat/completions", json={**_CHAT, "model": "notes.cloud"}
    ).json()

    message = body["choices"][0]["message"]
    assert message["reasoning_content"] == "Thought."
    assert "reasoning" not in message
    assert body["usage"]["total_tokens"] == 9


def test_chat_streams_with_usage_at_the_end(
    client: testclient.TestClient, network: conftest.FakeNetwork
) -> None:
    _bound(client)

    with client.stream(
        "POST",
        "/v1/chat/completions",
        json={**_CHAT, "model": "notes.cloud", "stream": True},
    ) as response:
        lines = [line for line in response.iter_lines() if line]

    assert _sent(network)["stream_options"] == {"include_usage": True}
    events = [json.loads(line[6:]) for line in lines[:-1]]
    assert events[0]["choices"][0]["delta"] == {"reasoning_content": "Thought."}
    assert "".join(
        e["choices"][0]["delta"].get("content", "")
        for e in events
        if e["choices"]
    ) == ("Hello")
    assert events[-1]["usage"]["completion_tokens"] == 2
    assert lines[-1] == "data: [DONE]"


def test_tools_need_the_declared_feature(
    client: testclient.TestClient, network: conftest.FakeNetwork
) -> None:
    _bound(client, features=[])

    response = client.post(
        "/v1/chat/completions",
        json={**_CHAT, "model": "notes.cloud", "tools": _TOOLS},
    )

    assert response.json()["code"] == "tools_unsupported"


def test_tools_reach_a_model_that_declares_them(
    client: testclient.TestClient, network: conftest.FakeNetwork
) -> None:
    _bound(client, features=["tools"])

    body = client.post(
        "/v1/chat/completions",
        json={
            **_CHAT,
            "model": "notes.cloud",
            "tools": _TOOLS,
            "tool_choice": "auto",
        },
    ).json()

    assert _sent(network)["tools"] == _TOOLS
    assert _sent(network)["tool_choice"] == "auto"
    assert body["choices"][0]["message"]["tool_calls"][0]["id"] == "call_1"


@pytest.mark.parametrize(
    ("kind", "features", "expected"),
    [
        ("openai", ["reasoning"], {"reasoning_effort": "none"}),
        ("gemini", ["reasoning"], {"reasoning_effort": "low"}),
        ("openrouter", ["reasoning"], {"reasoning": {"enabled": False}}),
        (
            "openai_compatible",
            ["reasoning"],
            {"chat_template_kwargs": {"enable_thinking": False}},
        ),
        ("openai", [], {}),
    ],
)
def test_thinking_takes_each_kinds_form(
    client: testclient.TestClient,
    network: conftest.FakeNetwork,
    kind: str,
    features: list[str],
    expected: dict,
) -> None:
    _bound(client, kind, features)

    client.post(
        "/v1/chat/completions",
        json={**_CHAT, "model": "notes.cloud", "thinking": False},
    )

    sent = _sent(network)
    for key in (
        "reasoning_effort",
        "reasoning",
        "chat_template_kwargs",
        "thinking",
    ):
        assert sent.get(key) == expected.get(key)


def test_anthropic_thinking_gets_a_budget_below_max_tokens(
    client: testclient.TestClient, network: conftest.FakeNetwork
) -> None:
    _bound(client, "anthropic", ["reasoning"])

    client.post(
        "/v1/chat/completions",
        json={**_CHAT, "model": "notes.cloud", "thinking": True},
    )

    sent = _sent(network)
    assert sent["thinking"]["budget_tokens"] < sent["max_tokens"]
    assert network.requests[-1].headers["x-api-key"] == _KEY


def test_openai_gets_max_completion_tokens(
    client: testclient.TestClient, network: conftest.FakeNetwork
) -> None:
    _bound(client, "openai")

    client.post(
        "/v1/chat/completions",
        json={**_CHAT, "model": "notes.cloud", "max_tokens": 50},
    )

    sent = _sent(network)
    assert sent["max_completion_tokens"] == 50
    assert "max_tokens" not in sent


def test_openrouter_is_told_not_to_keep_data(
    client: testclient.TestClient, network: conftest.FakeNetwork
) -> None:
    _bound(client, "openrouter")

    client.post("/v1/chat/completions", json={**_CHAT, "model": "notes.cloud"})

    assert _sent(network)["provider"] == {"data_collection": "deny"}


@pytest.mark.parametrize(
    ("status", "code", "answer"),
    [
        (401, "provider_key_rejected", 502),
        (403, "provider_refused", 400),
        (429, "provider_rate_limited", 429),
        (500, "provider_error", 502),
        (400, "provider_refused", 400),
    ],
)
def test_provider_errors_are_problems_without_the_key(
    client: testclient.TestClient,
    network: conftest.FakeNetwork,
    caplog: pytest.LogCaptureFixture,
    status: int,
    code: str,
    answer: int,
) -> None:
    caplog.set_level(logging.DEBUG)
    provider = _bound(client)
    network.cloud.failure = status
    network.cloud.headers = {"Retry-After": "7"}

    response = client.post(
        "/v1/chat/completions", json={**_CHAT, "model": "notes.cloud"}
    )

    assert response.status_code == answer
    assert response.json()["code"] == code
    assert _KEY not in response.text
    assert _KEY not in caplog.text
    if status == 429:
        assert response.headers["retry-after"] == "7"
    listed = client.get(f"/providers/{provider}").json()
    expected = "key_rejected" if status == 401 else "ok"
    assert listed["status"] == expected


def test_a_model_the_provider_dropped_is_not_found(
    client: testclient.TestClient, network: conftest.FakeNetwork
) -> None:
    _bound(client)
    network.cloud.models = ["other"]

    response = client.post(
        "/v1/chat/completions", json={**_CHAT, "model": "notes.cloud"}
    )

    assert response.status_code == 404
    assert response.json()["code"] == "provider_model_not_found"


def test_a_model_that_does_not_chat_is_refused_saying_so(
    client: testclient.TestClient, network: conftest.FakeNetwork
) -> None:
    provider = _bound(client)
    network.cloud.not_chat = ["gpt-x"]

    response = client.post(
        "/v1/chat/completions", json={**_CHAT, "model": "notes.cloud"}
    )

    assert response.status_code == 400
    assert response.json()["code"] == "not_a_chat_model"
    assert response.json()["detail"] == (
        'Your server says this model is not a chat model. It said: "This is '
        "not a chat model and thus not supported in the v1/chat/completions "
        'endpoint. Did you mean to use v1/completions?" Choose another of '
        "its models in Models › Providers."
    )
    assert client.get(f"/providers/{provider}").json()["status"] == "ok"


def test_an_unreachable_provider_is_marked(
    client: testclient.TestClient, network: conftest.FakeNetwork
) -> None:
    provider = _bound(client)
    network.cloud.down = True

    response = client.post(
        "/v1/chat/completions", json={**_CHAT, "model": "notes.cloud"}
    )

    assert response.json()["code"] == "provider_unreachable"
    assert client.get(f"/providers/{provider}").json()["status"] == (
        "unreachable"
    )


def test_remote_models_take_no_memory_and_never_load(
    client: testclient.TestClient,
) -> None:
    _bound(client)

    client.post("/v1/chat/completions", json={**_CHAT, "model": "notes.cloud"})

    assert client.get("/loaded").json() == []


def test_testing_again_clears_a_rejected_key(
    client: testclient.TestClient, network: conftest.FakeNetwork
) -> None:
    provider = _bound(client)
    network.cloud.failure = 401
    client.post("/v1/chat/completions", json={**_CHAT, "model": "notes.cloud"})
    network.cloud.failure = None

    checked = client.post(f"/providers/{provider}/test").json()

    assert checked["provider"]["status"] == "ok"
    assert [m["exposed"] for m in checked["available"]] == [False, True]


def test_a_new_key_is_kept_only_if_the_provider_takes_it(
    client: testclient.TestClient,
) -> None:
    provider = _add(client)["provider"]["id"]

    refused = client.patch(
        f"/providers/{provider}", json={"api_key": "sk-other-key"}
    )
    renamed = client.patch(f"/providers/{provider}", json={"name": "Lab"})
    tested = client.post(f"/providers/{provider}/test")

    assert refused.json()["code"] == "provider_key_rejected"
    assert renamed.json()["name"] == "Lab"
    assert tested.status_code == 200


def test_a_bound_model_stays_offered(client: testclient.TestClient) -> None:
    provider = _bound(client)

    response = client.put(f"/providers/{provider}/models", json={"models": []})

    assert response.status_code == 409
    assert response.json()["code"] == "remote_model_in_use"
    assert "notes.cloud" in response.json()["detail"]


def test_removing_a_provider_unbinds_its_roles(
    client: testclient.TestClient,
) -> None:
    provider = _bound(client)

    response = client.delete(f"/providers/{provider}")

    assert response.status_code == 204
    roles = [role["role"] for role in client.get("/roles").json()]
    assert "notes.cloud" not in roles
    assert client.get(f"/providers/{provider}").status_code == 404


def _system_role(client: testclient.TestClient, role: str) -> dict:
    return next(r for r in client.get("/roles").json() if r["role"] == role)


def test_removing_a_provider_rebinds_system_roles_to_a_local_model(
    client: testclient.TestClient,
) -> None:
    local = _system_role(client, "chat.default")["plan"]["variant"]
    conftest.download(client, local)
    provider = _add(client)["provider"]["id"]
    _expose(client, provider)
    client.put("/roles/chat.default", json={"variant": f"{provider}:gpt-x"})

    client.delete(f"/providers/{provider}")

    binding = _system_role(client, "chat.default")["binding"]
    assert binding["variant"] == local
    assert binding["origin"] == "auto"


def test_removing_a_provider_downloads_nothing_unasked(
    client: testclient.TestClient,
) -> None:
    provider = _add(client)["provider"]["id"]
    _expose(client, provider)
    client.put("/roles/chat.default", json={"variant": f"{provider}:gpt-x"})

    client.delete(f"/providers/{provider}")

    assert _system_role(client, "chat.default")["binding"] is None
    assert client.get("/downloads").json() == []


def _stream(client: testclient.TestClient) -> list[str]:
    with client.stream(
        "POST",
        "/v1/chat/completions",
        json={**_CHAT, "model": "notes.cloud", "stream": True},
    ) as response:
        assert response.status_code == 200
        return [line for line in response.iter_lines() if line]


# H1: a saved key goes only where it was entered for.


def test_a_new_address_needs_the_key_again(
    client: testclient.TestClient, network: conftest.FakeNetwork
) -> None:
    provider = _add(client)["provider"]["id"]
    sent = len(network.requests)

    refused = client.patch(
        f"/providers/{provider}",
        json={"base_url": "https://elsewhere.upstream.test/v1"},
    )

    assert refused.status_code == 400
    assert refused.json()["code"] == "provider_key_required"
    assert len(network.requests) == sent
    assert client.get(f"/providers/{provider}").json()["base_url"] == _URL


def test_a_new_address_with_its_key_is_tested_and_kept(
    client: testclient.TestClient, network: conftest.FakeNetwork
) -> None:
    provider = _bound(client)
    moved = "https://upstream.test/v2"

    response = client.patch(
        f"/providers/{provider}", json={"base_url": moved, "api_key": _KEY}
    )
    client.post("/v1/chat/completions", json={**_CHAT, "model": "notes.cloud"})

    assert response.status_code == 200
    assert response.json()["base_url"] == moved
    assert str(network.requests[-1].url) == f"{moved}/chat/completions"


def test_a_key_does_not_decrypt_for_another_address(
    client: testclient.TestClient, network: conftest.FakeNetwork
) -> None:
    provider = _bound(client)
    store = client.app.state.runtime.state
    # As if the state file were edited: the key stays, the address changes.
    store.put_provider(
        store.provider(provider).model_copy(
            update={"base_url": "https://evil.upstream.test/v1"}
        )
    )
    sent = len(network.requests)

    response = client.post(
        "/v1/chat/completions", json={**_CHAT, "model": "notes.cloud"}
    )

    assert response.json()["code"] == "provider_key_unreadable"
    assert len(network.requests) == sent


def test_a_key_saved_under_another_secret_is_unreadable(
    client: testclient.TestClient,
) -> None:
    provider = _bound(client)
    client.app.state.runtime.settings.secret_key = pydantic.SecretStr("new")

    chat = client.post(
        "/v1/chat/completions", json={**_CHAT, "model": "notes.cloud"}
    )
    tested = client.post(f"/providers/{provider}/test")

    assert chat.status_code == 409
    assert chat.json()["code"] == "provider_key_unreadable"
    assert "None" not in chat.json()["detail"]
    assert tested.json()["code"] == "provider_key_unreadable"


# L2: only a server of one's own takes an address.


def test_a_kind_with_its_own_address_takes_no_other(
    client: testclient.TestClient,
) -> None:
    created = client.post(
        "/providers",
        json={"kind": "openai", "base_url": _URL, "api_key": _KEY},
    )
    provider = _add(client, "openai")["provider"]["id"]
    patched = client.patch(
        f"/providers/{provider}", json={"base_url": _URL, "api_key": _KEY}
    )
    missing = client.post("/providers", json={"kind": "openai_compatible"})

    assert created.json()["code"] == "base_url_fixed"
    assert patched.json()["code"] == "base_url_fixed"
    assert missing.json()["code"] == "base_url_required"


# M1: a key can be removed.


def test_removing_the_key_sends_none(
    client: testclient.TestClient, network: conftest.FakeNetwork
) -> None:
    provider = _bound(client)
    network.cloud.key = None

    removed = client.patch(f"/providers/{provider}", json={"api_key": ""})
    chat = client.post(
        "/v1/chat/completions", json={**_CHAT, "model": "notes.cloud"}
    )

    assert removed.status_code == 200
    assert removed.json()["has_key"] is False
    assert chat.status_code == 200
    assert "authorization" not in network.requests[-1].headers


# H3: no redirect is followed.


@pytest.mark.parametrize("stream", [False, True])
def test_a_redirect_is_not_followed(
    client: testclient.TestClient,
    network: conftest.FakeNetwork,
    stream: bool,
) -> None:
    _bound(client, "anthropic")
    network.cloud.redirect = "http://10.0.0.5/steal"

    response = client.post(
        "/v1/chat/completions",
        json={**_CHAT, "model": "notes.cloud", "stream": stream},
    )

    assert response.status_code == 502
    assert response.json()["code"] == "provider_error"
    assert "10.0.0.5" in response.json()["detail"]
    assert all(r.url.host == "upstream.test" for r in network.requests)


def test_a_provider_that_redirects_its_model_list_is_not_added(
    client: testclient.TestClient, network: conftest.FakeNetwork
) -> None:
    network.cloud.redirect = "https://elsewhere.test/v1/models"

    response = client.post(
        "/providers",
        json={"kind": "openai_compatible", "base_url": _URL, "api_key": _KEY},
    )

    assert response.json()["code"] == "provider_error"
    assert client.get("/providers").json() == []
    assert all(r.url.host == "upstream.test" for r in network.requests)


# M3: a stream that fails midway says so.


def test_a_stream_split_anywhere_arrives_whole(
    client: testclient.TestClient,
) -> None:
    _bound(client)

    lines = _stream(client)

    assert lines[-1] == "data: [DONE]"
    text = "".join(
        json.loads(line[6:])["choices"][0]["delta"].get("content", "")
        for line in lines[:-1]
        if json.loads(line[6:])["choices"]
    )
    assert text == "Hello"


def test_a_stream_cut_midway_ends_with_an_error(
    client: testclient.TestClient, network: conftest.FakeNetwork
) -> None:
    _bound(client)
    network.cloud.cut = 2

    lines = _stream(client)

    assert "data: [DONE]" not in lines
    last = json.loads(lines[-1][6:])
    assert last["error"]["code"] == "provider_unreachable"
    assert "incomplete" in last["error"]["message"]
    assert network.cloud.streams[-1].closed


def test_a_providers_error_event_is_passed_on(
    client: testclient.TestClient, network: conftest.FakeNetwork
) -> None:
    _bound(client)
    network.cloud.error_event = {"error": {"code": 502, "message": "Overload"}}

    lines = _stream(client)

    assert any(json.loads(line[6:]).get("error") for line in lines[:-1])


def test_a_provider_that_takes_too_long_is_unreachable(
    client: testclient.TestClient, network: conftest.FakeNetwork
) -> None:
    _bound(client)
    network.cloud.slow = True

    response = client.post(
        "/v1/chat/completions", json={**_CHAT, "model": "notes.cloud"}
    )

    assert response.json()["code"] == "provider_unreachable"
    assert "took too long" in response.json()["detail"]


def test_a_client_that_leaves_closes_the_providers_stream(
    client: testclient.TestClient, network: conftest.FakeNetwork
) -> None:
    _bound(client)
    body = json.dumps({**_CHAT, "model": "notes.cloud", "stream": True})
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/v1/chat/completions",
        "raw_path": b"/v1/chat/completions",
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"authorization", f"Bearer {conftest.TOKEN}".encode()),
            (b"content-type", b"application/json"),
        ],
        "client": ("test", 1),
        "server": ("test", 80),
    }

    async def leave_after_the_first_chunk() -> None:
        started = asyncio.Event()
        asked = 0

        async def receive() -> dict:
            nonlocal asked
            asked += 1
            if asked == 1:
                return {"type": "http.request", "body": body.encode()}
            await started.wait()
            return {"type": "http.disconnect"}

        async def send(message: dict) -> None:
            if message["type"] == "http.response.body" and message["body"]:
                started.set()
                await asyncio.sleep(1)

        await client.app(scope, receive, send)

    client.portal.call(leave_after_the_first_chunk)

    assert network.cloud.streams[-1].closed


# H2: a local_only slot is never answered by a provider.


def test_a_local_only_role_is_never_sent_to_a_provider(
    client: testclient.TestClient, network: conftest.FakeNetwork
) -> None:
    _bound(client)
    sent = len(network.requests)

    refused = client.post(
        "/v1/chat/completions",
        json={**_CHAT, "model": "notes.cloud", "stream": True},
        headers={"X-Bloom-Local-Only": "notes.ears, notes.cloud"},
    )
    other = client.post(
        "/v1/chat/completions",
        json={**_CHAT, "model": "notes.cloud"},
        headers={"X-Bloom-Local-Only": "notes.ears"},
    )

    assert refused.status_code == 409
    assert refused.json()["code"] == "slot_local_only"
    assert len(network.requests) == sent + 1
    assert other.status_code == 200


# M5: addresses checked like the connectors', at every request.


@pytest.mark.parametrize(
    "url",
    [
        "http://169.254.169.254/v1",
        "https://169.254.169.254/v1",
        "http://[::ffff:169.254.169.254]/v1",
        "http://[fe80::1]/v1",
        "http://0.0.0.0/v1",
        "http://224.0.0.1/v1",
    ],
)
def test_link_local_and_reserved_addresses_are_never_allowed(
    client: testclient.TestClient, network: conftest.FakeNetwork, url: str
) -> None:
    response = client.post(
        "/providers", json={"kind": "openai_compatible", "base_url": url}
    )

    assert response.status_code == 400
    assert response.json()["code"] == "provider_url_invalid"
    assert network.requests == []


def test_the_address_is_checked_again_at_each_request(
    client: testclient.TestClient,
    network: conftest.FakeNetwork,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = client.post(
        "/providers",
        json={"kind": "openai_compatible", "base_url": "http://lan.test/v1"},
    )
    assert provider.json()["code"] == "provider_url_invalid"

    async def lan(hostname: str, port: int | None) -> list[str]:
        return ["192.168.1.20"]

    monkeypatch.setattr(providers, "addresses", lan)
    network.cloud.key = None
    added = client.post(
        "/providers",
        json={"kind": "openai_compatible", "base_url": "http://lan.test/v1"},
    )
    assert added.status_code == 201, added.text
    provider_id = added.json()["provider"]["id"]
    client.put(
        f"/providers/{provider_id}/models",
        json={"models": [{"model": "gpt-x"}]},
    )
    client.put("/roles/notes.lan", json={"variant": f"{provider_id}:gpt-x"})

    async def metadata(hostname: str, port: int | None) -> list[str]:
        return ["169.254.169.254"]

    monkeypatch.setattr(providers, "addresses", metadata)
    sent = len(network.requests)
    response = client.post(
        "/v1/chat/completions", json={**_CHAT, "model": "notes.lan"}
    )

    assert response.json()["code"] == "provider_url_invalid"
    assert len(network.requests) == sent


# M6: a status write keeps what an admin changed meanwhile.


def test_a_late_status_keeps_an_edit_made_meanwhile(
    client: testclient.TestClient,
) -> None:
    provider_id = _bound(client)
    store = client.app.state.runtime.state
    before = store.provider(provider_id)
    client.patch(f"/providers/{provider_id}", json={"name": "Renamed"})
    client.put(f"/providers/{provider_id}/models", json={"models": []})

    providers.record(
        store,
        before,
        providers.unreachable(before, httpx.ConnectError("gone")),
    )

    after = store.provider(provider_id)
    assert after.name == "Renamed"
    assert after.status == "unreachable"
    assert [m.model for m in after.models] == ["gpt-x"]


# Others: a missing model, a long message, Gemini's mark.


def test_a_model_its_provider_no_longer_offers_is_gone(
    client: testclient.TestClient,
) -> None:
    provider = _bound(client)
    client.app.state.runtime.state.delete_provider(provider)

    response = client.post(
        "/v1/chat/completions", json={**_CHAT, "model": "notes.cloud"}
    )

    assert response.status_code == 409
    assert response.json()["code"] == "remote_model_gone"


def test_a_key_across_the_cut_is_still_hidden() -> None:
    content = json.dumps({"error": {"message": "x" * 290 + _KEY}}).encode()

    said = providers.message(content, _KEY, "key")

    assert _KEY[:5] not in said


@pytest.mark.parametrize(
    ("kind", "mark"),
    [
        (state.Kind.GEMINI, "gemini"),
        (state.Kind.ANTHROPIC, "anthropic"),
        (state.Kind.OPENAI_COMPATIBLE, "cloud"),
    ],
)
def test_a_provider_shows_its_makers_mark(kind: state.Kind, mark: str) -> None:
    assert providers.logo(kind, _URL) == mark


def test_gemini_lists_its_models_with_its_own_key_header(
    client: testclient.TestClient, network: conftest.FakeNetwork
) -> None:
    _add(client, "gemini")

    listed = next(r for r in network.requests if "pageSize" in r.url.params)
    assert listed.headers["x-goog-api-key"] == conftest.UPSTREAM_KEY
    assert "authorization" not in listed.headers


@pytest.mark.parametrize(
    ("kind", "other"),
    [
        (
            "openrouter",
            {
                "id": "img/draw",
                "architecture": {"output_modalities": ["image"]},
            },
        ),
        (
            "gemini",
            {
                "name": "models/embed-z",
                "supportedGenerationMethods": ["embedContent"],
            },
        ),
    ],
)
def test_a_model_that_does_not_chat_is_not_offered(
    client: testclient.TestClient,
    network: conftest.FakeNetwork,
    kind: str,
    other: dict,
) -> None:
    network.cloud.others = [other]

    available = _add(client, kind)["available"]

    assert [m["model"] for m in available] == ["gem-y", "gpt-x"]
