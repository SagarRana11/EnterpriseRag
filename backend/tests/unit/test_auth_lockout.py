"""AC-AUTH-09 / FR-AUTH-12: lockout after consecutive failures, with a frozen clock."""

from datetime import datetime, timedelta
from unittest.mock import patch

import pytest

from app.modules.auth import security, service
from app.modules.auth.models import User
from tests.unit.auth_fakes import NOW, PASSWORD, FakeRepo, make_user, settings, sync

S = settings()  # threshold 5, 15 minutes
WRONG = "wrong password!!"


async def _fail(repo: FakeRepo, n: int, now: datetime = NOW) -> None:
    for _ in range(n):
        with pytest.raises(service.AuthError):
            await service.login(repo, S, "user@example.com", WRONG, now=now)


async def _ok(repo: FakeRepo, now: datetime = NOW) -> service.TokenPair:
    return await service.login(repo, S, "user@example.com", PASSWORD, now=now)


def _user(repo: FakeRepo) -> User:
    return next(iter(repo.users.values()))


@sync
async def test_ac_auth_09_counts_failures_and_commits() -> None:
    repo = FakeRepo(make_user())
    await _fail(repo, 4)
    assert _user(repo).failed_logins == 4 and _user(repo).locked_until is None
    assert repo.commits == 4


@sync
async def test_ac_auth_09_fifth_failure_locks_for_15_minutes() -> None:
    repo = FakeRepo(make_user())
    await _fail(repo, 5)
    assert _user(repo).locked_until == NOW + timedelta(minutes=15)
    with pytest.raises(service.AuthError):
        await _ok(repo, NOW + timedelta(minutes=14))  # right password still refused


@sync
async def test_ac_auth_09_lock_expires() -> None:
    repo = FakeRepo(make_user())
    await _fail(repo, 5)
    await _ok(repo, NOW + timedelta(minutes=15))
    assert _user(repo).locked_until is None and _user(repo).failed_logins == 0


@sync
async def test_ac_auth_09_failures_while_locked_do_not_extend() -> None:
    repo = FakeRepo(make_user())
    await _fail(repo, 5)
    await _fail(repo, 3, NOW + timedelta(minutes=1))
    assert _user(repo).locked_until == NOW + timedelta(minutes=15)


@sync
async def test_ac_auth_09_success_resets_counter() -> None:
    repo = FakeRepo(make_user())
    await _fail(repo, 4)
    await _ok(repo)
    assert _user(repo).failed_logins == 0
    await _fail(repo, 4)
    assert _user(repo).locked_until is None


@sync
async def test_ac_auth_09_after_expiry_needs_full_threshold_again() -> None:
    repo = FakeRepo(make_user())
    await _fail(repo, 5)
    later = NOW + timedelta(minutes=16)
    await _fail(repo, 1, later)
    locked_until = _user(repo).locked_until
    assert locked_until is not None and locked_until < later  # one failure: not relocked


@sync
async def test_ac_auth_09_locked_path_still_runs_hash_check() -> None:
    repo = FakeRepo(make_user())
    await _fail(repo, 5)
    with patch("app.modules.auth.service.verify_password", wraps=security.verify_password) as spy:
        with pytest.raises(service.AuthError):
            await _ok(repo)
    spy.assert_called_once()  # NFR-AUTH-04: same work as an unlocked check


@sync
async def test_ac_auth_09_inactive_user_refused_and_counted() -> None:
    repo = FakeRepo(make_user(active=False))
    with pytest.raises(service.AuthError):
        await _ok(repo)
    await _fail(repo, 1)
    assert _user(repo).failed_logins == 1
