from datetime import UTC, datetime, timedelta

from serviceflow.domain.policies import duplicate_part_allowed, warranty_active


def test_warranty_is_active_before_the_365_day_expiry_boundary() -> None:
    purchased_at = datetime(2025, 1, 1, tzinfo=UTC)

    assert warranty_active(purchased_at, purchased_at + timedelta(days=365) - timedelta(seconds=1))


def test_warranty_expires_at_the_365_day_boundary() -> None:
    purchased_at = datetime(2025, 1, 1, tzinfo=UTC)

    assert not warranty_active(purchased_at, purchased_at + timedelta(days=365))


def test_same_part_is_allowed_at_the_30_day_boundary() -> None:
    confirmed_at = datetime(2025, 1, 1, tzinfo=UTC)

    assert duplicate_part_allowed(confirmed_at, confirmed_at + timedelta(days=30))


def test_same_part_is_blocked_before_the_30_day_boundary() -> None:
    confirmed_at = datetime(2025, 1, 1, tzinfo=UTC)

    assert not duplicate_part_allowed(
        confirmed_at, confirmed_at + timedelta(days=30) - timedelta(seconds=1)
    )
