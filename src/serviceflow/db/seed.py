"""Deterministic, public synthetic data for local ServiceFlow demonstrations."""

import hashlib
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid5

from sqlalchemy import select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from serviceflow.db.models import Asset, Customer, Inventory, Membership, Slot, Tenant
from serviceflow.db.session import build_engine
from serviceflow.settings import Settings

_NAMESPACE = UUID("a21647ad-1c88-4bc2-92e7-8e7c4f1f575f")
_TENANTS = (("northstar", "Northstar Home"), ("harbor", "Harbor Appliance"))


def _identifier(*parts: str) -> UUID:
    return uuid5(_NAMESPACE, ":".join(parts))


def _token(subject: str) -> str:
    return f"public-synthetic-{subject}-token"


def _account(
    subject: str, tenant_id: UUID, customer_id: UUID, customer_name: str, tenant_name: str
) -> dict[str, str | UUID]:
    return {
        "subject": subject,
        "token": _token(subject),
        "tenant_id": tenant_id,
        "customer_id": customer_id,
        "customer_name": customer_name,
        "tenant_name": tenant_name,
    }


def seed_demo(session: Session, now: datetime) -> list[dict[str, str | UUID]]:
    """Add missing demo rows only; existing rows and any booking state are untouched."""
    now = now.astimezone(UTC)
    accounts: list[dict[str, str | UUID]] = []
    for tenant_slug, tenant_name in _TENANTS:
        tenant_id = _identifier("tenant", tenant_slug)
        if session.get(Tenant, tenant_id) is None:
            session.add(Tenant(id=tenant_id, name=tenant_name))
        session.flush()
        for part in ("filter", "motor"):
            if session.get(Inventory, (tenant_id, part)) is None:
                session.add(Inventory(tenant_id=tenant_id, part=part, available=10, reserved=0))
        for slot_number in range(1, 21):
            slot_id = _identifier("slot", tenant_slug, str(slot_number))
            if session.get(Slot, slot_id) is None:
                session.add(
                    Slot(
                        id=slot_id,
                        tenant_id=tenant_id,
                        starts_at=now + timedelta(days=slot_number),
                        version=1,
                    )
                )
        for customer_number in range(1, 21):
            customer_id = _identifier("customer", tenant_slug, str(customer_number))
            customer_name = f"{tenant_name} Customer {customer_number:02d}"
            if session.get(Customer, customer_id) is None:
                session.add(Customer(id=customer_id, tenant_id=tenant_id, name=customer_name))
            asset_id = _identifier("asset", tenant_slug, str(customer_number))
            if session.get(Asset, asset_id) is None:
                session.add(
                    Asset(
                        id=asset_id,
                        tenant_id=tenant_id,
                        customer_id=customer_id,
                        name=f"ServiceFlow {tenant_slug.title()} Unit {customer_number:02d}",
                        purchased_at=now - timedelta(days=180),
                        version=1,
                    )
                )
            subject = f"demo-{tenant_slug}-{customer_number:02d}"
            if session.get(Membership, subject) is None:
                session.add(
                    Membership(
                        subject=subject,
                        token_hash=hashlib.sha256(_token(subject).encode()).hexdigest(),
                        tenant_id=tenant_id,
                        customer_id=customer_id,
                    )
                )
            accounts.append(_account(subject, tenant_id, customer_id, customer_name, tenant_name))
    session.flush()
    return accounts


def demo_accounts(session: Session) -> list[dict[str, str | UUID]]:
    rows = session.execute(
        select(
            Membership.subject,
            Membership.tenant_id,
            Membership.customer_id,
            Customer.name,
            Tenant.name,
        )
        .join(
            Customer,
            (Customer.tenant_id == Membership.tenant_id) & (Customer.id == Membership.customer_id),
        )
        .join(Tenant, Tenant.id == Membership.tenant_id)
        .order_by(Membership.subject)
    )
    return [
        _account(subject, tenant_id, customer_id, customer_name, tenant_name)
        for subject, tenant_id, customer_id, customer_name, tenant_name in rows
    ]


def _require_local_seed(settings: Settings) -> None:
    url = make_url(settings.database_url.get_secret_value())
    if settings.environment not in {"development", "test"} or url.host not in {
        "127.0.0.1",
        "localhost",
        "::1",
    }:
        raise RuntimeError("Demo seed is only permitted for a local development or test database")


def main() -> None:
    settings = Settings()
    _require_local_seed(settings)
    engine = build_engine(settings)
    try:
        with Session(engine) as session:
            accounts = seed_demo(session, datetime.now(UTC))
            session.commit()
        print(f"Seeded or retained {len(accounts)} public synthetic demo accounts.")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
