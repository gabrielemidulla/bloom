"""Tests of the v1 to-do endpoints."""

from fastapi import status
from fastapi import testclient

_TODOS_URL = "/api/v1/todos"


def _create(client: testclient.TestClient, text: str) -> dict:
    response = client.post(_TODOS_URL, json={"text": text})
    assert response.status_code == status.HTTP_201_CREATED
    return response.json()


def test_create_todo_strips_text(client: testclient.TestClient) -> None:
    todo = _create(client, "  buy milk  ")

    assert todo["text"] == "buy milk"
    assert isinstance(todo["id"], int)


def test_create_todo_rejects_blank_text(
    client: testclient.TestClient,
) -> None:
    response = client.post(_TODOS_URL, json={"text": "   "})

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


def test_list_todos_oldest_first(client: testclient.TestClient) -> None:
    first = _create(client, "first")
    second = _create(client, "second")

    response = client.get(_TODOS_URL)

    assert response.status_code == status.HTTP_200_OK
    assert response.json() == [first, second]


def test_update_todo_replaces_text(client: testclient.TestClient) -> None:
    todo = _create(client, "draft")

    response = client.put(f"{_TODOS_URL}/{todo['id']}", json={"text": "done"})

    assert response.status_code == status.HTTP_200_OK
    assert response.json() == {**todo, "text": "done"}


def test_delete_todo_removes_it(client: testclient.TestClient) -> None:
    todo = _create(client, "temporary")

    response = client.delete(f"{_TODOS_URL}/{todo['id']}")

    assert response.status_code == status.HTTP_204_NO_CONTENT
    assert client.get(_TODOS_URL).json() == []


def test_missing_todo_returns_404(client: testclient.TestClient) -> None:
    update = client.put(f"{_TODOS_URL}/0", json={"text": "x"})
    delete = client.delete(f"{_TODOS_URL}/0")

    assert update.status_code == status.HTTP_404_NOT_FOUND
    assert delete.status_code == status.HTTP_404_NOT_FOUND
