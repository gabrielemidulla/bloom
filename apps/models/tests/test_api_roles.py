"""Tests of the role endpoints."""

from fastapi import testclient


def test_list_roles_shows_unbound_system_roles_with_a_suggestion(
    client: testclient.TestClient,
) -> None:
    roles = {r["role"]: r for r in client.get("/roles").json()}

    assert set(roles) == {
        "chat.default",
        "embed.default",
        "stt.default",
        "image.default",
    }
    chat = roles["chat.default"]
    assert chat["system"] is True
    assert chat["binding"] is None
    assert chat["plan"]["variant"] == "tiny-q8"
    assert roles["image.default"]["plan"]["variant"] == "painter-q4"


def test_put_role_by_model_picks_the_best_fitting_variant(
    client: testclient.TestClient,
) -> None:
    response = client.put("/roles/chat.default", json={"model": "tiny-chat"})

    body = response.json()
    assert response.status_code == 200
    assert body["binding"]["variant"] == "tiny-q8"
    assert body["binding"]["origin"] == "admin"
    assert body["plan"]["source"] == "admin"
    assert body["plan"]["downloaded"] is False


def test_put_role_by_variant_binds_even_when_too_big(
    client: testclient.TestClient,
) -> None:
    response = client.put("/roles/notes.big", json={"variant": "big-q4"})

    body = response.json()
    assert body["binding"]["model"] == "big-chat"
    assert body["plan"]["device"] is None
    assert "needs 19.5 GB" in body["plan"]["reason"]


def test_put_role_by_model_that_fits_nowhere_is_409(
    client: testclient.TestClient,
) -> None:
    response = client.put("/roles/notes.big", json={"model": "big-chat"})

    assert response.status_code == 409
    assert response.json()["code"] == "does_not_fit"


def test_put_role_rejects_unknown_ids(client: testclient.TestClient) -> None:
    model = client.put("/roles/a.b", json={"model": "nope"})
    variant = client.put("/roles/a.b", json={"variant": "nope"})
    mismatched = client.put(
        "/roles/a.b", json={"model": "big-chat", "variant": "tiny-q4"}
    )

    assert model.json()["code"] == "model_not_found"
    assert variant.json()["code"] == "variant_not_found"
    assert mismatched.json()["code"] == "variant_not_found"


def test_put_role_validates_the_body(client: testclient.TestClient) -> None:
    neither = client.put("/roles/a.b", json={})
    bad_name = client.put("/roles/Bad", json={"model": "tiny-chat"})

    assert neither.status_code == 422
    assert bad_name.status_code == 422


def test_system_role_takes_only_its_capability(
    client: testclient.TestClient,
) -> None:
    response = client.put("/roles/chat.default", json={"model": "embedder"})

    assert response.status_code == 400
    assert response.json()["code"] == "capability_mismatch"


def test_role_keeps_its_capability(client: testclient.TestClient) -> None:
    client.put("/roles/notes.brain", json={"model": "tiny-chat"})

    response = client.put("/roles/notes.brain", json={"model": "embedder"})

    assert response.json()["code"] == "capability_mismatch"


def test_rebinding_an_embedding_role_needs_acknowledgement(
    client: testclient.TestClient,
) -> None:
    first = client.put("/roles/embed.default", json={"model": "embedder"})
    refused = client.put(
        "/roles/embed.default", json={"model": "other-embedder"}
    )
    accepted = client.put(
        "/roles/embed.default",
        json={"model": "other-embedder", "acknowledge_reindex": True},
    )

    assert first.json()["binding"]["dimensions"] == 8
    assert refused.status_code == 409
    assert refused.json()["code"] == "reindex_required"
    assert accepted.json()["binding"]["model"] == "other-embedder"


def test_same_embedding_model_rebinds_freely(
    client: testclient.TestClient,
) -> None:
    client.put("/roles/embed.default", json={"model": "embedder"})

    response = client.put(
        "/roles/embed.default", json={"variant": "embedder-q8", "keep_alive": 9}
    )

    assert response.json()["binding"]["keep_alive"] == 9


def test_put_role_external_hides_the_key(
    client: testclient.TestClient,
) -> None:
    response = client.put(
        "/roles/notes.cloud",
        json={
            "external": {
                "base_url": "https://upstream.test/v1",
                "model": "gpt-x",
                "api_key": "up-key",
            },
            "capability": "chat",
        },
    )

    body = response.json()
    assert body["binding"]["external"] == {
        "base_url": "https://upstream.test/v1",
        "model": "gpt-x",
        "has_api_key": True,
    }
    assert "up-key" not in response.text
    assert body["plan"]["engine"] == "external"


def test_external_embedding_role_needs_dimensions(
    client: testclient.TestClient,
) -> None:
    response = client.put(
        "/roles/notes.vectors",
        json={
            "external": {"base_url": "https://upstream.test/v1", "model": "e"},
            "capability": "embed",
        },
    )

    assert response.json()["code"] == "dimensions_required"


def test_delete_role(client: testclient.TestClient) -> None:
    client.put("/roles/notes.brain", json={"model": "tiny-chat"})

    deleted = client.delete("/roles/notes.brain")
    again = client.delete("/roles/notes.brain")

    assert deleted.status_code == 204
    assert again.status_code == 404
    assert again.json()["code"] == "role_not_found"
    assert "notes.brain" not in {r["role"] for r in client.get("/roles").json()}
