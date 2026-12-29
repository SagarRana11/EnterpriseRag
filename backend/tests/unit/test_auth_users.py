"""AC-AUTH-07 / AC-AUTH-08 / FR-AUTH-08, FR-AUTH-09, BR-AUTH-01, BR-AUTH-03: user management."""

import uuid

import pytest

from app.modules.auth import service
from app.modules.auth.models import Role, User
from app.modules.auth.security import hash_refresh_token, verify_password
from tests.unit.auth_fakes import NOW, PASSWORD, TENANT, FakeRepo, make_user, settings, sync

S = settings()
TEMP = "temporary password 1"
NEW = "brand new password 2"


def _me(user: User) -> service.CurrentUser:
    return service.CurrentUser(
        id=user.id,
        email=user.email,
        role=user.role.value,
        tenant_id=user.tenant_id,
        must_change_password=user.must_change_password,
    )


def _setup() -> tuple[FakeRepo, User, User]:
    admin = make_user("admin@example.com", role=Role.ADMIN)
    user = make_user()
    return FakeRepo(admin, user), admin, user


@sync
async def test_ac_auth_07_create_user_must_change_password() -> None:
    repo, admin, _ = _setup()
    created = await service.create_user(repo, _me(admin), "New@Example.com", TEMP, Role.USER)
    assert created.email == "new@example.com" and created.must_change_password is True
    assert created.tenant_id == TENANT
    stored = repo.users[created.id]
    assert verify_password(TEMP, stored.password_hash)


@sync
async def test_ac_auth_07_duplicate_email_conflict() -> None:
    repo, admin, _ = _setup()
    with pytest.raises(service.ConflictError):
        await service.create_user(repo, _me(admin), "USER@example.com", TEMP, Role.USER)


@sync
async def test_ac_auth_07_list_and_get() -> None:
    repo, admin, user = _setup()
    users = await service.list_users(repo, _me(admin))
    assert [u.email for u in users] == ["admin@example.com", "user@example.com"]
    assert (await service.get_user(repo, _me(admin), user.id)).id == user.id
    with pytest.raises(service.NotFoundError):
        await service.get_user(repo, _me(admin), uuid.uuid4())


@sync
async def test_ac_auth_07_other_tenant_user_not_found() -> None:
    repo, admin, user = _setup()
    user.tenant_id = uuid.uuid4()
    with pytest.raises(service.NotFoundError):
        await service.get_user(repo, _me(admin), user.id)


@sync
async def test_ac_auth_07_change_role_and_disable() -> None:
    repo, admin, user = _setup()
    out = await service.update_user(repo, _me(admin), user.id, role=Role.ADMIN, is_active=None)
    assert out.role == "admin"
    pair = await service.login(repo, S, "user@example.com", PASSWORD, now=NOW)
    out = await service.update_user(repo, _me(admin), user.id, role=None, is_active=False)
    assert out.is_active is False
    # BR-AUTH-05: disable revokes refresh tokens.
    assert repo.tokens[hash_refresh_token(pair.refresh_token)].revoked_at is not None


@pytest.mark.parametrize(("role", "active"), [(Role.USER, None), (None, False)])
@sync
async def test_br_auth_03_admin_cannot_demote_or_disable_self(
    role: Role | None, active: bool | None
) -> None:
    repo, admin, _ = _setup()
    other = make_user("admin2@example.com", role=Role.ADMIN)
    repo.users[other.id] = other
    with pytest.raises(service.ConflictError):
        await service.update_user(repo, _me(admin), admin.id, role=role, is_active=active)


@pytest.mark.parametrize(("role", "active"), [(Role.USER, None), (None, False)])
@sync
async def test_br_auth_03_last_active_admin_protected(
    role: Role | None, active: bool | None
) -> None:
    repo, admin, _ = _setup()
    target = make_user("admin2@example.com", role=Role.ADMIN)
    repo.users[target.id] = target
    admin.is_active = False  # caller still authorised in this test; target is the last one
    with pytest.raises(service.ConflictError):
        await service.update_user(repo, _me(admin), target.id, role=role, is_active=active)


@sync
async def test_ac_auth_08_reset_forces_change_and_revokes() -> None:
    repo, admin, user = _setup()
    user.failed_logins, user.locked_until = 3, NOW
    pair = await service.login(repo, S, "user@example.com", PASSWORD, now=NOW.replace(year=2027))
    await service.reset_password(repo, _me(admin), user.id, TEMP)
    assert user.must_change_password is True and verify_password(TEMP, user.password_hash)
    assert user.failed_logins == 0 and user.locked_until is None
    assert repo.tokens[hash_refresh_token(pair.refresh_token)].revoked_at is not None


@sync
async def test_ac_auth_08_change_password_clears_flag_and_revokes_others() -> None:
    repo, _, user = _setup()
    user.must_change_password = True
    old = await service.login(repo, S, "user@example.com", PASSWORD, now=NOW)
    fresh = await service.change_password(repo, S, _me(user), PASSWORD, NEW, now=NOW)
    assert user.must_change_password is False and verify_password(NEW, user.password_hash)
    assert repo.tokens[hash_refresh_token(old.refresh_token)].revoked_at is not None
    assert repo.tokens[hash_refresh_token(fresh.refresh_token)].revoked_at is None


@sync
async def test_ac_auth_08_change_password_requires_current() -> None:
    repo, _, user = _setup()
    with pytest.raises(service.AuthError):
        await service.change_password(repo, S, _me(user), "wrong password!", NEW, now=NOW)
    assert verify_password(PASSWORD, user.password_hash)
