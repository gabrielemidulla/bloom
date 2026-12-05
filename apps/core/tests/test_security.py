"""Tests of passwords and module UI tokens."""

from app import security


def test_password_hashes_verify() -> None:
    hashed = security.hash_password("correct horse")

    assert hashed.startswith("$argon2id$")
    assert security.verify_password(hashed, "correct horse")
    assert not security.verify_password(hashed, "wrong horse")
    assert not security.verify_password(None, "correct horse")


def test_ui_token_is_bound_to_module_and_expiry() -> None:
    token, _ = security.sign_ui_token("key", "notes", "session-1", 600)
    expired, _ = security.sign_ui_token("key", "notes", "session-1", -1)

    assert security.verify_ui_token("key", token, "notes") == "session-1"
    assert security.verify_ui_token("key", token, "other") is None
    assert security.verify_ui_token("other-key", token, "notes") is None
    assert security.verify_ui_token("key", expired, "notes") is None
    assert security.verify_ui_token("key", "ui.garbage", "notes") is None
