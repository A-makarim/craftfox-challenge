"""Read-only fixture inputs. Copy before changing a scenario."""
from typing import Any

import pytest

from craftfox.catalog import Catalog, load_catalog
from craftfox.extraction import load_fixtures
from craftfox.solver import solve_thread
from run_eval import DATA, _load


@pytest.fixture(autouse=True)
def disable_live_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    # Running pytest from a shell used for live evaluation must never spend credits.
    monkeypatch.delenv("CRAFTFOX_LIVE_LLM", raising=False)


@pytest.fixture(scope="module")
def cat() -> Catalog:
    return load_catalog(DATA / "merchant_catalog_hostile.csv")


@pytest.fixture(scope="module")
def fx() -> dict[str, Any]:
    return load_fixtures(DATA / "extraction_fixtures.json")


@pytest.fixture(scope="module")
def threads() -> dict[str, dict[str, Any]]:
    return {t["thread_id"]: t for t in _load("whatsapp_event_streams.json")}


@pytest.fixture(scope="module")
def golds(threads: dict[str, Any], cat: Catalog, fx: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {k: solve_thread(t, cat, fx) for k, t in threads.items()}
