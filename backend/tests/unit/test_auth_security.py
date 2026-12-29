"""NFR-AUTH-01 / NFR-AUTH-04 / BR-AUTH-04 / AC-AUTH-13: password hashing and policy."""

from unittest.mock import patch

import pytest

from app.modules.auth import security

GOOD = "correct horse battery"


def test_ac_auth_13_hash_is_argon2id() -> None:
    hashed = security.hash_password(GOOD)
    assert hashed.startswith("$argon2id$")
    assert GOOD not in hashed


def test_ac_auth_13_hash_is_salted() -> None:
    assert security.hash_password(GOOD) != security.hash_password(GOOD)


def test_ac_auth_13_verify_round_trip() -> None:
    hashed = security.hash_password(GOOD)
    assert security.verify_password(GOOD, hashed) is True
    assert security.verify_password(GOOD + "x", hashed) is False


def test_ac_auth_13_verify_rejects_malformed_hash() -> None:
    assert security.verify_password(GOOD, "not-a-hash") is False


def test_nfr_auth_04_verify_unknown_user_runs_dummy_hash() -> None:
    with patch.object(security._hasher, "verify", wraps=security._hasher.verify) as spy:
        assert security.verify_password(GOOD, None) is False
    spy.assert_called_once()


@pytest.mark.parametrize("pw", ["a" * 12, "a" * 128])
def test_br_auth_04_policy_accepts_bounds(pw: str) -> None:
    security.validate_password_policy(pw)


@pytest.mark.parametrize("pw", ["", "a" * 11, "a" * 129])
def test_br_auth_04_policy_rejects_out_of_bounds(pw: str) -> None:
    with pytest.raises(security.PasswordPolicyError):
        security.validate_password_policy(pw)


def test_br_auth_04_hash_enforces_policy() -> None:
    with pytest.raises(security.PasswordPolicyError):
        security.hash_password("short")
