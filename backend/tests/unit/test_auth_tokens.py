"""AC-AUTH-03..05 / FR-AUTH-03..06, FR-AUTH-11, BR-AUTH-05: login, refresh rotation, logout."""

import uuid
from datetime import timedelta

import jwt
import pytest

from app.modules.auth import service
from app.modules.auth.security import decode_access_token, hash_refresh_token
from tests.unit.auth_fakes import NOW, PASSWORD, FakeRepo, make_user, settings, sync

S = settings()


async def _login(repo: FakeRepo, email: str = "user@example.com") -> service.TokenPair:
    return await service.login(repo, S, email, PASSWORD, now=NOW)


@sync
async def test_ac_auth_03_login_returns_jwt_with_claims() -> None:
    user = make_user()
    pair = await _login(FakeRepo(user))
    claims = jwt.decode(
        pair.access_token, "s" * 32, algorithms=["HS256"], options={"verify_exp": False}
    )
    assert set(claims) == {"sub", "tenant_id", "role", "exp", "iat", "jti"}
    assert claims["sub"] == str(user.id) and claims["role"] == "user"
    assert claims["tenant_id"] == str(user.tenant_id)
    assert claims["exp"] - claims["iat"] == 15 * 60
    assert pair.token_type == "bearer"  # noqa: S105 and pair.expires_in == 15 * 60


@sync
async def test_ac_auth_03_login_stores_only_refresh_hash() -> None:
    repo = FakeRepo(make_user())
    pair = await _login(repo)
    (stored,) = repo.tokens.values()
    assert stored.token_hash == hash_refresh_token(pair.refresh_token)
    assert pair.refresh_token not in stored.token_hash
    assert stored.expires_at == NOW + timedelta(days=7)


@sync
async def test_ac_auth_03_login_email_case_insensitive() -> None:
    await _login(FakeRepo(make_user()), "User@Example.COM")


@pytest.mark.parametrize(
    ("email", "password"),
    [("user@example.com", "wrong password!"), ("nobody@example.com", PASSWORD)],
)
@sync
async def test_ac_auth_03_bad_credentials_rejected(email: str, password: str) -> None:
    with pytest.raises(service.AuthError):
        await service.login(FakeRepo(make_user()), S, email, password, now=NOW)


@sync
async def test_br_auth_05_disabled_user_cannot_login() -> None:
    with pytest.raises(service.AuthError):
        await _login(FakeRepo(make_user(active=False)))


@sync
async def test_ac_auth_04_refresh_rotates() -> None:
    repo = FakeRepo(make_user())
    first = await _login(repo)
    second = await service.refresh(repo, S, first.refresh_token, now=NOW)
    assert second.refresh_token != first.refresh_token
    old = repo.tokens[hash_refresh_token(first.refresh_token)]
    new = repo.tokens[hash_refresh_token(second.refresh_token)]
    assert old.revoked_at == NOW and new.revoked_at is None
    assert new.family_id == old.family_id


@sync
async def test_ac_auth_04_reuse_revokes_all_user_tokens() -> None:
    repo = FakeRepo(make_user())
    first = await _login(repo)
    other_session = await _login(repo)
    await service.refresh(repo, S, first.refresh_token, now=NOW)
    with pytest.raises(service.AuthError):
        await service.refresh(repo, S, first.refresh_token, now=NOW)
    assert all(t.revoked_at is not None for t in repo.tokens.values())
    assert repo.commits >= 3  # revocation committed despite the error
    with pytest.raises(service.AuthError):
        await service.refresh(repo, S, other_session.refresh_token, now=NOW)


@sync
async def test_ac_auth_04_unknown_and_expired_refresh_rejected() -> None:
    repo = FakeRepo(make_user())
    pair = await _login(repo)
    with pytest.raises(service.AuthError):
        await service.refresh(repo, S, "not-a-token", now=NOW)
    with pytest.raises(service.AuthError):
        await service.refresh(repo, S, pair.refresh_token, now=NOW + timedelta(days=7))


@sync
async def test_br_auth_05_disabled_user_cannot_refresh() -> None:
    user = make_user()
    repo = FakeRepo(user)
    pair = await _login(repo)
    user.is_active = False
    with pytest.raises(service.AuthError):
        await service.refresh(repo, S, pair.refresh_token, now=NOW)


@sync
async def test_ac_auth_05_logout_revokes() -> None:
    user = make_user()
    repo = FakeRepo(user)
    pair = await _login(repo)
    await service.logout(repo, user.id, pair.refresh_token, now=NOW)
    assert repo.tokens[hash_refresh_token(pair.refresh_token)].revoked_at == NOW
    with pytest.raises(service.AuthError):
        await service.refresh(repo, S, pair.refresh_token, now=NOW)


@sync
async def test_ac_auth_05_logout_unknown_token_is_noop() -> None:
    await service.logout(FakeRepo(), uuid.uuid4(), "unknown", now=NOW)


@sync
async def test_ac_auth_05_logout_ignores_other_users_token() -> None:
    repo = FakeRepo(make_user())
    pair = await _login(repo)
    await service.logout(repo, uuid.uuid4(), pair.refresh_token, now=NOW)
    assert repo.tokens[hash_refresh_token(pair.refresh_token)].revoked_at is None


@sync
async def test_fr_auth_11_current_user_from_token() -> None:
    user = make_user()
    repo = FakeRepo(user)
    pair = await _login(repo)
    me = await service.current_user(repo, S, pair.access_token, now=NOW)
    assert (me.id, me.email, me.role, me.tenant_id) == (user.id, user.email, "user", user.tenant_id)
    assert me.must_change_password is False


@sync
async def test_fr_auth_11_current_user_rejects_bad_tokens() -> None:
    user = make_user()
    repo = FakeRepo(user)
    pair = await _login(repo)
    for token in (pair.access_token + "x", "garbage"):
        with pytest.raises(service.AuthError):
            await service.current_user(repo, S, token, now=NOW)
    with pytest.raises(service.AuthError):
        await service.current_user(repo, S, pair.access_token, now=NOW + timedelta(minutes=16))
    user.is_active = False
    with pytest.raises(service.AuthError):
        await service.current_user(repo, S, pair.access_token, now=NOW)


def test_fr_auth_04_decode_rejects_other_algorithms() -> None:
    token = jwt.encode({"sub": str(uuid.uuid4())}, "s" * 64, algorithm="HS512")
    with pytest.raises(jwt.InvalidTokenError):
        decode_access_token(token, S, now=NOW)


@sync
async def test_fr_auth_04_tenant_claim_must_match_user() -> None:
    user = make_user()
    repo = FakeRepo(user)
    pair = await _login(repo)
    user.tenant_id = uuid.uuid4()
    with pytest.raises(service.AuthError):
        await service.current_user(repo, S, pair.access_token, now=NOW)
