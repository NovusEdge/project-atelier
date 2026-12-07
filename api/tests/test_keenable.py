from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

from app.clients.keenable import retry_wait


def test_retry_after_is_seconds_or_a_date_and_never_raises_or_waits_long():
    soon = datetime.now(UTC) + timedelta(seconds=5)
    assert 3 < retry_wait(format_datetime(soon, usegmt=True)) <= 5
    assert retry_wait("3") == 3
    assert retry_wait("120") == 10
    assert retry_wait(format_datetime(datetime(2001, 1, 1, tzinfo=UTC))) == 0
    assert retry_wait(None) == retry_wait("soon") == retry_wait("nan") == 1
