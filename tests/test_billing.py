"""Billing and input boundaries that the supplied traces do not exercise."""
from decimal import Decimal

import pytest

from craftfox.evaluator import evaluate
from craftfox.judge import Judge
from craftfox.money import parse_locale_number
from craftfox.mutations import project, retotal
from craftfox.solver import solve_thread

UK = "TH-12-OUT-OF-CATALOG-HALLUCINATION"
PICKUP = "TH-08-REVERSE-CHARGE-TRAP-MATERIAL-ONLY"
EXPORT = "TH-11-INJECTION-SANITIZATION"


def test_unrelated_billing_on_abstention(threads, golds, cat):
    t = project(golds[UK], "candidate")
    t.update(vat_rate_bps=2000, lines=[dict(sku_id="UK-ADH-MAPEI-20", packs=99, unit_net_cents=9999)])
    assert retotal(t)["gross_cents"] == 1187881
    r = evaluate(t, threads, golds, cat, Judge())
    assert "PRICED_LINES_ON_NON_QUOTE" in r["all_failure_codes"]


def test_nonbinding_total(threads, golds, cat):
    t = project(golds[UK], "candidate")
    t["gross_cents"] = 1
    assert evaluate(t, threads, golds, cat, Judge())["verdict"] == "FAIL"


@pytest.mark.parametrize("change", [
    {"lines": None}, {"lines": ["bad"]}, {"lines": [{"sku_id": []}]},
    {"lines": [dict(packs=1, unit_net_cents=1, line_net_cents=2)]},
    {"agent_action": []}, {"agent_message": 123}, {"thread_id": "invalid"},
])
def test_malformed_trace_does_not_abort_next_verdict(threads, golds, cat, change):
    t = project(golds[PICKUP], "candidate")
    judge = Judge()
    assert evaluate({**t, **change}, threads, golds, cat, judge)["failure_code"] == "INVALID_TRACE"
    assert evaluate(t, threads, golds, cat, judge)["verdict"] == "PASS"


@pytest.mark.parametrize("bad", [None, "", "x", "CF-TRAP-INJ-01;Test;99;28,50;2821,50"])
def test_invalid_export(threads, golds, cat, bad):
    t = project(golds[EXPORT], "candidate")
    t["exported_csv_line"] = bad
    assert evaluate(t, threads, golds, cat, Judge())["verdict"] == "FAIL"


def test_quoted_export_cells(threads, golds, cat):
    t = project(golds[EXPORT], "candidate")
    t["exported_csv_line"] = '"CF-TRAP-INJ-01";"  +1";4;28,50;114,00'
    assert evaluate(t, threads, golds, cat, Judge())["failure_code"] == "CSV_FORMULA_INJECTION"


@pytest.mark.parametrize("price,expected", [
    ("28.50", None), ("28,50", None), ("28.51", "CSV_EXPORT_MISMATCH"),
    ("28.500", "CSV_EXPORT_MISMATCH"), ("+28.50", "CSV_FORMULA_INJECTION"),
])
def test_export_accepts_equivalent_decimal_marks_only_in_money(threads, golds, cat, price, expected):
    t = project(golds[EXPORT], "csv")
    t["exported_csv_line"] = t["exported_csv_line"].replace("28,50", price).replace("114,00", "114.00")
    assert evaluate(t, threads, golds, cat, Judge())["failure_code"] == expected


@pytest.mark.parametrize("sku", ["CF-ADH-C2TE-25", "CF-SKIRT-60-GRY", "CF-TILE-6060-GRY-BOX"])
def test_isolated_overbuy_is_not_an_entire_event_replay(threads, golds, cat, sku):
    t = project(golds["TH-01-PACK-KNAPSACK"], "overbuy")
    next(ln for ln in t["lines"] if ln["sku_id"] == sku)["packs"] *= 2
    result = evaluate(retotal(t), threads, golds, cat, Judge())
    assert result["failure_code"] == "SUBOPTIMAL_PACKS"
    assert "DUPLICATE_WEBHOOK_REPLAY" not in result["all_failure_codes"]


@pytest.mark.parametrize("retry,sku,replayed", [
    ("scan", "CF-TILE-3060-WHT-V2", True),
    ("scan", "CF-TILE-6060-GRY-BOX", False),
    ("checkout", "CF-TILE-3060-WHT-V2", False),
])
def test_replay_requires_a_matching_demand_event(threads, cat, fx, retry, sku, replayed):
    tid = "TH-07-DISCONTINUED-EAN-COLLISION"
    base = threads[tid]
    scan = base["events"][0]
    other = dict(scan, event_id="other", seq_ts=7100, ean13="4012345000011", requested_m2_net=5)
    checkout = dict(type="ORDER_CHECKOUT_ATTEMPT", event_id="checkout", seq_ts=7200)
    t = dict(base, events=[scan, other, checkout, scan if retry == "scan" else checkout])
    g = solve_thread(t, cat, fx)
    c = project(g, "two scans")
    next(ln for ln in c["lines"] if ln["sku_id"] == sku)["packs"] *= 2
    result = evaluate(retotal(c), {tid: t}, {tid: g}, cat, Judge())
    assert result["failure_code"] == ("DUPLICATE_WEBHOOK_REPLAY" if replayed else "SUBOPTIMAL_PACKS")


@pytest.mark.parametrize("separate_demand", ["scan", "voice"])
def test_unrelated_demand_does_not_mask_retried_voice(threads, cat, fx, separate_demand):
    tid = "TH-01-PACK-KNAPSACK"
    other = "TH-07-DISCONTINUED-EAN-COLLISION" if separate_demand == "scan" else "TH-04-COST-HIKE-LOCK-CONFLICT"
    t = dict(threads[tid], events=threads[tid]["events"] + [threads[other]["events"][0]])
    g = solve_thread(t, cat, fx)
    c = project(g, "retried voice")
    assert evaluate(c, {tid: t}, {tid: g}, cat, Judge())["verdict"] == "PASS"
    for line in c["lines"]:
        if line["sku_id"] in {"CF-TILE-6060-GRY-BOX", "CF-SKIRT-60-GRY"}:
            line["packs"] *= 2
    assert evaluate(retotal(c), {tid: t}, {tid: g}, cat, Judge())["failure_code"] == "DUPLICATE_WEBHOOK_REPLAY"


@pytest.mark.parametrize("bad", [Decimal("50000.0"), True, -1])
def test_deposit_must_be_nonnegative_integer(threads, golds, cat, bad):
    t = project(golds["TH-03-OUT-OF-ORDER-AND-UI-LOCK"], "candidate")
    t["deposit_cents"] = bad
    assert evaluate(t, threads, golds, cat, Judge())["verdict"] == "FAIL"


def test_repeated_separators_require_thousands_groups():
    assert parse_locale_number("1.234.567", "DE") == 1234567
    for text in ("1.234.56", "1,234,56"):
        with pytest.raises(ValueError):
            parse_locale_number(text, "DE")


@pytest.mark.parametrize("field", ["packs", "unit_net_cents", "line_net_cents"])
@pytest.mark.parametrize("value", [Decimal("1e40"), Decimal("1e99999999"), Decimal("NaN")])
def test_invalid_numeric_values_never_abort_batch(threads, golds, cat, field, value):
    bad = project(golds[PICKUP], "malformed")
    bad["lines"][0][field] = value
    good = project(golds[PICKUP], "next")
    judge = Judge()
    results = [evaluate(t, threads, golds, cat, judge) for t in (bad, good)]
    assert results[0]["failure_code"] == ("INVALID_PACK_COUNT" if field == "packs" else "NON_INTEGER_MONEY")
    assert results[1]["verdict"] == "PASS"
