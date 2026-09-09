"""Bind public local Keycloak demo subjects to server-owned customer/staff roles."""

import json
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from serviceflow.db.auth_models import AuthPrincipal
from serviceflow.db.seed import _identifier, _require_local_seed, seed_demo
from serviceflow.db.session import build_engine
from serviceflow.domain.handoffs import backfill_existing_handoffs
from serviceflow.settings import Settings


def main() -> None:
    settings = Settings(synthetic_auth=False, oidc_enabled=True)
    _require_local_seed(settings)
    if settings.oidc_issuer != "http://127.0.0.1:8081/realms/serviceflow":
        raise SystemExit("This seed is only for the bundled local Keycloak realm")
    realm = json.loads(Path("ops/keycloak/serviceflow-realm.json").read_text())
    engine = build_engine(settings)
    try:
        with Session(engine) as session:
            seed_demo(session, datetime.now(UTC))
            count = 0
            for user in realm["users"]:
                kind, tenant = user["username"].split("-")
                if kind not in {"customer", "agent", "agent2"} or tenant not in {
                    "harbor",
                    "northstar",
                }:
                    raise SystemExit("Unexpected bundled identity mapping")
                existing = session.scalar(
                    select(AuthPrincipal).where(
                        AuthPrincipal.issuer == settings.oidc_issuer,
                        AuthPrincipal.subject == user["id"],
                    )
                )
                if existing is None:
                    session.add(
                        AuthPrincipal(
                            issuer=settings.oidc_issuer,
                            subject=user["id"],
                            tenant_id=_identifier("tenant", tenant),
                            customer_id=(
                                _identifier("customer", tenant, "20")
                                if kind == "customer"
                                else None
                            ),
                            role="customer" if kind == "customer" else "agent",
                            display_name=user["username"],
                            enabled=True,
                        )
                    )
                    count += 1
            session.flush()
            cases = backfill_existing_handoffs(session, datetime.now(UTC))
            session.commit()
        print(f"Added {count} local identity bindings and {cases} existing handoff cases.")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
