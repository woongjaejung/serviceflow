from uuid import UUID

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from serviceflow.db.models import Inventory, OutboxJob, ReplacementRecord
from serviceflow.domain import actions, replacements
from serviceflow.domain.contracts import Actor

pytestmark = pytest.mark.integration


def test_replacement_confirmation_reserves_stock_and_enqueues_once(booking_env):
    env = booking_env
    account = env.accounts[0]
    actor = Actor(account["tenant_id"], account["customer_id"])
    asset_id = env.assets()[0]["id"]
    with Session(env.engine) as session:
        inventory = session.get(Inventory, {"tenant_id": actor.tenant_id, "part": "filter"})
        if inventory is None:
            session.add(
                Inventory(tenant_id=actor.tenant_id, part="filter", available=1, reserved=0)
            )
        else:
            inventory.available = 1
            inventory.reserved = 0
        session.commit()
    with Session(env.engine) as session:
        action = replacements.propose(
            session,
            actor,
            asset_id,
            "filter",
            "demo-home",
            "replacement-key",
            env.now[0],
        )
        session.commit()
        card = actions.action_view(session, action)
    with Session(env.engine) as session:
        confirmed = actions.confirm(
            session,
            actor,
            action.id,
            UUID(card["confirmation"]["id"]),
            card["payload_hash"],
            env.now[0],
        )
        session.commit()
        assert confirmed.status == "QUEUED"
    with Session(env.engine) as session:
        inventory = session.scalar(
            select(Inventory).where(
                Inventory.tenant_id == actor.tenant_id, Inventory.part == "filter"
            )
        )
        assert inventory is not None
        assert (inventory.available, inventory.reserved) == (0, 1)
        replacement = session.scalar(
            select(ReplacementRecord).where(ReplacementRecord.action_id == action.id)
        )
        assert replacement is not None
        job = session.scalar(select(OutboxJob).where(OutboxJob.action_id == action.id))
        assert job is not None and job.status == "READY"
