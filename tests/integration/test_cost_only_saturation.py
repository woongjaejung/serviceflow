"""Money reservations remain atomic when the optional request-count cap is off."""

from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from serviceflow.adapters.budget import budget_status, finish_call, reserve_call
from serviceflow.adapters.llm import AdapterError
from serviceflow.settings import Settings


def test_cost_only_concurrency_cannot_overspend_and_unknown_cost_survives_restart(
    migrated_postgres,
):
    engine = migrated_postgres[1]
    # A reservation with input bound1000 and max output1024 is1429 microUSD.
    config = Settings(_env_file=None, llm_max_calls=None, llm_budget_micro_usd=2858)

    def attempt(_):
        call_id = uuid4()
        try:
            reserve_call(engine, config, call_id, 1000)
            return call_id
        except AdapterError as exc:
            assert exc.code == "MODEL_BUDGET_LIMIT"
            return None

    with ThreadPoolExecutor(max_workers=10) as pool:
        ids = [call_id for call_id in pool.map(attempt, range(10)) if call_id is not None]
    assert len(ids) == 2
    for call_id in ids:
        finish_call(engine, call_id, None, 20, "MODEL_TIMEOUT")
    reloaded = Settings(_env_file=None, llm_max_calls=None, llm_budget_micro_usd=2858)
    status = budget_status(engine, reloaded)
    assert status["calls"] == 2
    assert status["charged_or_reserved_usd"] == 0.002858
    assert status["remaining_usd"] == 0
    assert attempt(0) is None
