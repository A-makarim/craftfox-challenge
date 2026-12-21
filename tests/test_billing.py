"""Billing and input boundaries that the supplied traces do not exercise."""
from decimal import Decimal

import pytest

from craftfox.evaluator import evaluate
from craftfox.judge import Judge
from craftfox.money import parse_locale_number
from craftfox.mutations import project, retotal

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
