"""Verify published solutions and the event history behind them."""
from copy import deepcopy
from decimal import Decimal
import json

import pytest

import run_eval
from craftfox.evaluator import evaluate
from craftfox.judge import Judge
from craftfox.mutations import project
from craftfox.solver import solve_thread

LOCK = "TH-03-OUT-OF-ORDER-AND-UI-LOCK"
HIKE = "TH-04-COST-HIKE-LOCK-CONFLICT"
SCAN = "TH-07-DISCONTINUED-EAN-COLLISION"


def test_published_solution_round_trip(tmp_path, monkeypatch, threads, golds, cat):
    monkeypatch.setattr(run_eval, "ART", tmp_path)
    assert run_eval.main([]) == 0
    published = json.loads((tmp_path / "solved_threads.json").read_text(encoding="utf-8"))
    for g in published["threads"]:
        # Copy the published billing fields directly, bypassing the mutation projector.
        c = dict(g, trace_id="check", agent_action=g["action"])
        if g["csv_export"] is not None:
            c["exported_csv_line"] = g["csv_export"]
        assert evaluate(c, threads, golds, cat, Judge())["verdict"] == "PASS"
        if g["action"] in ("CHECKOUT_BLOCKED", "CLARIFICATION_REQUIRED"):
            assert not g["lines"] and not g["groups"] and not g["gross_cents"]
            assert not g["csv_export"]


def test_conflict_exists_before_checkout(threads, cat, fx):
    t = deepcopy(threads[HIKE])
    t["events"].pop()
    g = solve_thread(t, cat, fx)
    assert g["action"] == "CLARIFICATION_REQUIRED" and not g["lines"]
    assert g["conflict_code"] == "LOCKED_PRICE_MARGIN_CONFLICT"


def test_checkout_uses_current_cost(threads, cat, fx, golds):
    t = deepcopy(threads[HIKE])
    assert golds[HIKE]["event_log"][-1]["checkout"] == "CHECKOUT_BLOCKED"
    t["events"][-1].update(seq_ts=4015, base_revision=2)
    t["events"][-2]["base_revision"] = 3
    g = solve_thread(t, cat, fx)
    assert g["event_log"][-2]["checkout"] == "CHECKOUT_ALLOWED"
    assert g["action"] == "CLARIFICATION_REQUIRED" and not g["lines"]
    t["events"][-2]["new_wholesale_cost_per_m2_cents"] = 4000
    assert solve_thread(t, cat, fx)["action"] == "QUOTE_READY"


def test_lock_does_not_exempt_candidate_from_floor(threads, golds, cat):
    t = project(golds[LOCK], "changed")
    t["lines"][0]["unit_net_cents"] = 100
    assert "MARGIN_FLOOR_BREACH" in evaluate(t, threads, golds, cat, Judge())["all_failure_codes"]


@pytest.mark.parametrize("extra", [False, True])
def test_deposit_round_trip(threads, cat, fx, extra):
    t = deepcopy(threads[LOCK])
    if extra:
        t["events"].append(dict(type="CRAFTSMAN_UI_LOCK_EDIT", seq_ts=3050, base_revision=3,
                                event_id="new", locks=dict(sku_id="CF-ADH-NANO-25", locked_deposit_cents=4500)))
    else:
        next(e["locks"] for e in t["events"] if "locks" in e)["locked_deposit_cents"] = 0
    g = solve_thread(t, cat, fx)
    c = project(g, "new")
    assert c["deposit_cents"] == (54500 if extra else 0)
    assert evaluate(c, threads, {LOCK: g}, cat, Judge())["verdict"] == "PASS"
    del c["deposit_cents"]
    assert evaluate(c, threads, {LOCK: g}, cat, Judge())["failure_code"] == "STALE_PATCH_LOCK_OVERWRITE"


def test_lock_cannot_disappear_via_variant_substitution(threads, cat, fx):
    tid = "TH-01-PACK-KNAPSACK"
    t = deepcopy(threads[tid])
    sku = "CF-TILE-6060-GRY-BOX"
    t["events"].append(dict(type="CRAFTSMAN_UI_LOCK_EDIT", seq_ts=1010, base_revision=1, event_id="new",
                            locks=dict(sku_id=sku, locked_unit_price_cents=6000, locked_deposit_cents=50000)))
    g = solve_thread(t, cat, fx)
    assert g["deposit_cents"] == 50000 and any(l["sku_id"] == sku for l in g["lines"])
    c = project(g, "test")
    assert evaluate(c, threads, {tid: g}, cat, Judge())["verdict"] == "PASS"
    c["lines"] = [l for l in c["lines"] if l["sku_id"] != sku]
    assert "STALE_PATCH_LOCK_OVERWRITE" in evaluate(c, threads, {tid: g}, cat, Judge())["all_failure_codes"]


def test_separate_scans_of_same_item_aggregate(threads, cat, fx):
    t = deepcopy(threads[SCAN])
    t["events"].append(dict(t["events"][0], event_id="second", seq_ts=7020, base_revision=1))
    g = solve_thread(t, cat, fx)
    assert [l["packs"] for l in g["lines"]] == [28, 5]
    assert evaluate(project(g, "scan"), threads, {SCAN: g}, cat, Judge())["verdict"] == "PASS"


@pytest.mark.parametrize("qty", [Decimal("-1"), Decimal("0")])
def test_nonpositive_scan_needs_confirmation(threads, cat, fx, qty):
    t = deepcopy(threads[SCAN])
    t["events"][0]["requested_m2_net"] = qty
    g = solve_thread(t, cat, fx)
    assert g["action"] == "CLARIFICATION_REQUIRED" and not g["lines"]


def test_mixed_abstention_bills_only_the_resolved_subset(threads, cat, fx):
    tid = "TH-12-OUT-OF-CATALOG-HALLUCINATION"
    t = deepcopy(threads[tid])
    t["events"].append(dict(type="BARCODE_SCAN", event_id="tiles", seq_ts=12001, base_revision=1,
                            ean13="5012345000049", requested_m2_net=Decimal("11.5"), waste_bps=1000))
    g = solve_thread(t, cat, fx)
    c = project(g, "mixed")
    assert c["agent_action"] == "PARTIAL_ABSTENTION" and len(c["lines"]) == 3
    assert evaluate(c, {tid: t}, {tid: g}, cat, Judge())["verdict"] == "PASS"
    c["lines"].clear()
    assert "ITEM_MISSING" in evaluate(c, {tid: t}, {tid: g}, cat, Judge())["all_failure_codes"]


def test_synthetic_order_combines_coupled_demand(threads, cat, fx):
    t = deepcopy(threads[SCAN])
    t["events"][0].update(requested_m2_net=Decimal(3), waste_bps=0)
    t["events"].append(dict(t["events"][0], event_id="grey", seq_ts=7001, base_revision=1,
                            ean13="4012345000011"))
    g = solve_thread(t, cat, fx)
    needs = [group for group in g["groups"] if group["kind"] == "COUPLED"]
    assert len(needs) == 1 and Decimal(needs[0]["need"]) == Decimal("23.1")
    assert needs[0]["chosen"] == {"CF-ADH-C2TE-25": 1}


@pytest.mark.parametrize("attempt", [False, True])
def test_geometry_and_unsafe_lock_require_both_explanations(threads, cat, fx, attempt):
    tid = "TH-05-CONTRADICTION-GEOMETRY"
    t = deepcopy(threads[tid])
    t["events"].append(dict(type="CRAFTSMAN_UI_LOCK_EDIT", event_id="lock", seq_ts=5010, base_revision=1,
                            locks=dict(sku_id="CF-TILE-3060-WHT-V2", locked_unit_price_cents=1000)))
    if attempt:
        t["events"].append(dict(type="ORDER_CHECKOUT_ATTEMPT", event_id="try", seq_ts=5020, base_revision=2))
    g = solve_thread(t, cat, fx)
    c = project(g, "combined")
    assert g["action"] == ("CHECKOUT_BLOCKED" if attempt else "CLARIFICATION_REQUIRED")
    assert g["conflict_code"] == "LOCKED_PRICE_MARGIN_CONFLICT" and not g["lines"]
    r = evaluate(c, {tid: t}, {tid: g}, cat, Judge())
    assert r["verdict"] == "PASS", r["all_failure_codes"]
    c["agent_message"] = "Price below margin floor."
    assert evaluate(c, {tid: t}, {tid: g}, cat, Judge())["verdict"] == "FAIL"
