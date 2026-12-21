import json
from decimal import Decimal

import pytest

from craftfox.catalog import load_catalog
from craftfox.extraction import extract
from scripts.propose_intent import propose
from run_eval import DATA


def draft(change, uncertain=False):
    item = dict(query="Alpine Blue", qty="2.5", unit="m2", waste_bps=1000)
    item.update(change)
    obj = {"mentions": [item], "uncertain": uncertain}
    block = {"type": "output_text", "text": json.dumps(obj)}
    return {"status": "completed", "output": [{"type": "message", "content": [block]}]}


def test_draft_needs_explicit_approval():
    text = "2.5 m2 Alpine Blue plus 10% waste"
    result = propose(text, lambda payload: draft({}))
    event = dict(type="VOICE_ASR", transcript=text)
    assert result["status"] == "REVIEW_REQUIRED" and extract(event, {}).cache == "MISS"
    approved = {result["key"]: result["draft"]}
    assert extract(event, approved).mentions[0].qty == Decimal("2.5")


@pytest.mark.parametrize("change", [{"sku": "invented"}, {"qty": "NaN"}, {"qty": "0.0"},
                                    {"unit": "pcs"}, {"query": "unknown"}, {"waste_bps": True}])
def test_invalid_drafts_are_rejected(change):
    with pytest.raises(ValueError):
        propose("Alpine Blue", lambda payload: draft(change))


def test_uncertain_draft_is_rejected():
    with pytest.raises(ValueError):
        propose("Alpine Blue", lambda payload: draft({}, uncertain=True))


@pytest.mark.parametrize("measure,expected", [("MTR", "m"), ("MTK", "m2"), ("PCE", None), ("other", None)])
def test_explicit_measure_overrides_piece_description(tmp_path, measure, expected):
    lines = (DATA / "merchant_catalog_hostile.csv").read_text(encoding="utf-8").splitlines()
    row = next(s for s in lines if s.startswith("CF-SKIRT-60-GRY;"))
    feed = tmp_path / "feed.csv"
    feed.write_text(lines[0] + ";pack_coverage_unit\n" + row + ";" + measure, encoding="utf-8")
    assert load_catalog(feed).get("CF-SKIRT-60-GRY").coverage_unit == expected
