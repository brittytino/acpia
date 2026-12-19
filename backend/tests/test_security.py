import asyncio
from types import SimpleNamespace

import jwt
import pytest
from fastapi import HTTPException

from app.config import settings
from app.core import security


def run(coro):
    return asyncio.run(coro)


def test_password_hash_verifies_and_is_salted():
    first = security.hash_password("correct horse battery")
    second = security.hash_password("correct horse battery")
    assert first != second
    assert security.verify_password("correct horse battery", first)
    assert not security.verify_password("wrong", first)


def test_garbage_hash_is_rejected_not_raised():
    assert security.verify_password("anything", "not-a-bcrypt-hash") is False


def test_bcrypt_72_byte_limit_is_handled_consistently():
    """bcrypt ignores everything past 72 bytes. Truncating explicitly keeps hashing and checking in agreement."""
    long_password = "a" * 72
    hashed = security.hash_password(long_password + "tail-one")
    assert security.verify_password(long_password + "tail-two", hashed)  # documented limitation
    assert not security.verify_password("b" * 72, hashed)


def test_token_round_trip_carries_subject_and_role():
    payload = security.decode_token(security.issue_token("user-1", "officer"))
    assert payload["sub"] == "user-1"
    assert payload["role"] == "officer"


def test_expired_token_is_rejected(monkeypatch):
    monkeypatch.setattr(settings, "JWT_EXPIRE_MINUTES", -1)
    token = security.issue_token("user-1", "officer")
    with pytest.raises(jwt.ExpiredSignatureError):
        security.decode_token(token)


def test_token_signed_with_another_key_or_tampered_is_rejected():
    forged = jwt.encode({"sub": "user-1", "role": "admin"}, "another-key-another-key-another-key", algorithm="HS256")
    with pytest.raises(jwt.InvalidSignatureError):
        security.decode_token(forged)

    token = security.issue_token("user-1", "citizen")
    header, body, signature = token.split(".")
    with pytest.raises(jwt.PyJWTError):
        security.decode_token(f"{header}.{body[:-2]}xx.{signature}")


def test_get_current_user_rejects_bad_tokens_with_401():
    credentials = SimpleNamespace(credentials="garbage")
    with pytest.raises(HTTPException) as error:
        run(security.get_current_user(credentials=credentials, db=None))
    assert error.value.status_code == 401


def test_require_role_allows_listed_roles_and_returns_the_user():
    check = security.require_role("officer", "admin")
    user = SimpleNamespace(role="officer")
    assert run(check(current_user=user)) is user


def test_require_role_blocks_other_roles_with_403_naming_the_requirement():
    check = security.require_role("officer")
    with pytest.raises(HTTPException) as error:
        run(check(current_user=SimpleNamespace(role="citizen")))
    assert error.value.status_code == 403
    assert "officer" in error.value.detail and "citizen" in error.value.detail
