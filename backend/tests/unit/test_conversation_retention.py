"""FR-OPS-03: retention can be switched off, and is on by default for 90 days."""

from app.modules.conversation.jobs import conversation_cron
from tests.unit.settings_fakes import make_settings


def test_ac_ops_03_retention_setting() -> None:
    assert make_settings().conversation_retention_days == 90
    assert [c.name for c in conversation_cron(make_settings())] == ["cron:retention_job"]
    assert conversation_cron(make_settings(conversation_retention_days=0)) == []
