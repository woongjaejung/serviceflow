"""Offline structural checks for the S9 v2 fixture; no fixture text is reported."""

from __future__ import annotations

import json
from pathlib import Path

CATALOG_PATH = Path(__file__).parents[2] / "evals/multiturn/data/catalog-v2.json"
FAMILIES = {"booking_create", "booking_change", "replacement", "handoff_resume"}


def test_v2_catalog_has_one_journey_for_each_family_language_and_split():
    journeys = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))

    assert len(journeys) == 16
    assert {journey["id"] for journey in journeys} == {
        f"MT2-{number:03d}" for number in range(1, 17)
    }
    assert {(j["family"], j["language"], j["split"]) for j in journeys} == {
        (family, language, split)
        for family in FAMILIES
        for language in {"ko", "en"}
        for split in {"dev", "holdout"}
    }


def test_v2_catalog_params_and_turn_structure_are_bounded():
    journeys = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))

    for journey in journeys:
        assert 0 <= journey["params"]["customer_index"] < 40
        assert isinstance(journey["initial"], str) and journey["initial"].strip()
        assert all(isinstance(message, str) and message.strip() for message in journey["followups"])
        if journey["family"] in {"booking_create", "booking_change"}:
            assert len(journey["followups"]) == 1
            assert journey["params"]["slot_index"] in range(5)
        elif journey["family"] == "replacement":
            assert len(journey["followups"]) == 2
            assert journey["params"]["part"] in {"filter", "motor"}
            assert journey["params"]["destination"] in {"demo-home", "demo-office"}
        else:
            assert len(journey["followups"]) == 1
