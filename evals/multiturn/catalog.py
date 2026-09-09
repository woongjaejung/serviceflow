"""Immutable 16-journey catalog.  Reports expose identifiers, never customer text."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

CATALOG_VERSION = "multiturn-v1"
CATALOG_HASH = "edb71a3249d56bc68c38653b3cacc854f78a8d6d5432f777481b6ed4cd6a9170"
CATALOGS = {
    "multiturn-v3": (
        "catalog-v3.json",
        "f5bab0431e58d7f7bedba57d957cfc8b0b6ad8431069c86d614190802f02b743",
    ),
    CATALOG_VERSION: ("catalog.json", CATALOG_HASH),
    "multiturn-v2": (
        "catalog-v2.json",
        "f46f2ae549dc51fc505fbc14cd77f65782199c998b904cc2c7c87b2d5c20c84a",
    ),
}
FAMILIES = frozenset({"booking_create", "booking_change", "replacement", "handoff_resume"})


def _path(path: Path | None = None, version: str = CATALOG_VERSION) -> Path:
    if version not in CATALOGS:
        raise ValueError("unknown catalog version")
    return path or Path(__file__).with_name("data") / CATALOGS[version][0]


def catalog_sha256(path: Path | None = None, *, version: str = CATALOG_VERSION) -> str:
    return hashlib.sha256(_path(path, version).read_bytes()).hexdigest()


def load_journeys(
    path: Path | None = None, *, version: str = CATALOG_VERSION
) -> list[dict[str, Any]]:
    if catalog_sha256(path, version=version) != CATALOGS[version][1]:
        raise ValueError("multiturn catalog does not match its frozen hash")
    journeys = json.loads(_path(path, version).read_text(encoding="utf-8"))
    if not isinstance(journeys, list) or len(journeys) != 16:
        raise ValueError("multiturn catalog must contain exactly 16 journeys")
    ids = [row.get("id") for row in journeys]
    if len(set(ids)) != 16 or any(not isinstance(value, str) for value in ids):
        raise ValueError("multiturn catalog has invalid IDs")
    if {row.get("family") for row in journeys} != FAMILIES:
        raise ValueError("multiturn catalog must cover all families")
    if (
        sum(row.get("split") == "dev" for row in journeys) != 8
        or sum(row.get("split") == "holdout" for row in journeys) != 8
    ):
        raise ValueError("multiturn catalog must have eight dev and eight holdout journeys")
    for row in journeys:
        if row.get("language") not in {"ko", "en"} or not isinstance(row.get("initial"), str):
            raise ValueError("multiturn catalog has invalid language or initial message")
        if not isinstance(row.get("followups"), list) or not 1 <= len(row["followups"]) <= 2:
            raise ValueError("multiturn catalog has invalid followups")
    expected = {
        (family, language, split)
        for family in FAMILIES
        for language in ("ko", "en")
        for split in ("dev", "holdout")
    }
    if {(r["family"], r["language"], r["split"]) for r in journeys} != expected:
        raise ValueError("catalog must cover each family/language/split exactly once")
    return journeys


def validate_selection(journeys: list[dict[str, Any]]) -> str:
    """Return one matching frozen version; mixed/changed selections are rejected."""
    if len({row.get("id") for row in journeys}) != len(journeys):
        raise ValueError("duplicate journey selection")
    for version in CATALOGS:
        locked = {row["id"]: row for row in load_journeys(version=version)}
        if journeys and all(
            row.get("id") in locked and row == locked[row["id"]] for row in journeys
        ):
            return version
    raise ValueError("selection must be an unmodified subset of one frozen catalog")


def select_journeys(
    split: str = "all", limit: int | None = None, *, version: str = CATALOG_VERSION
) -> list[dict[str, Any]]:
    if split not in {"all", "dev", "holdout"}:
        raise ValueError("invalid split")
    selected = [
        row for row in load_journeys(version=version) if split == "all" or row["split"] == split
    ]
    if limit is not None:
        if limit < 1:
            raise ValueError("limit must be positive")
        selected = selected[:limit]
    return selected


def selection_metadata(journeys: list[dict[str, Any]]) -> dict[str, Any]:
    """Only IDs and classifications: protect held-out phrasing in evidence and CLI output."""
    return {
        "planned_journeys": len(journeys),
        "journeys": [
            {key: journey[key] for key in ("id", "family", "split", "language")}
            for journey in journeys
        ],
    }
