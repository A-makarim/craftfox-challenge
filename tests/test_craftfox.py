from __future__ import annotations

import copy
import itertools
import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

import run_eval
from craftfox import mutations as mut
from craftfox.catalog import Catalog, csv_safe, load_catalog
from craftfox.evaluator import evaluate
from craftfox.extraction import load_fixtures
from craftfox.judge import Judge, SchemaError, validate
from craftfox.money import parse_locale_number, to_cents
from craftfox.solver import PriceCtx, knapsack, margin_ok, min_floor_price, solve_thread

DATA = Path(__file__).resolve().parents[1] / "data"


def _load(name: str) -> Any:
    return json.loads((DATA / name).read_text(encoding="utf-8"), parse_float=Decimal)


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
def golds(threads, cat, fx) -> dict[str, dict[str, Any]]:
    return {k: solve_thread(t, cat, fx) for k, t in threads.items()}


def lines(g: dict[str, Any]) -> dict[str, tuple[int, int]]:
    return {ln["sku_id"]: (ln["packs"], ln["unit_net_cents"]) for ln in g["lines"]}


# --- money & catalog ---------------------------------------------------------------------------

@pytest.mark.parametrize("raw,market,cents", [
    ("1.295,00", "DE", 129500), ("1,44", "DE", 144), ("1,580.00", "UK", 158000), ("2.88", "UK", 288),
    ("1.040,00", "DE", 104000), ("4.20", "UK", 420), ("25,0", "DE", 2500), ("1", "DE", 100), ("-10,00", "DE", -1000)])
def test_locale_parsing(raw, market, cents):
    assert to_cents(raw, market) == cents


@pytest.mark.parametrize("raw", ["+-1,00", "1.2.3,4,5", "NaN", "Infinity", "", "1,,0"])
def test_malformed_numbers_rejected(raw):
    with pytest.raises(ValueError):
        parse_locale_number(raw, "DE")


def test_catalog_sanitisation(cat):
    assert set(cat.quarantined) == {"CF-TRAP-BADUNIT", "CF-TRAP-NEGPRICE"}
    assert len([p for p in cat.products.values() if p.active]) == 102  # checksum is NOT a filter
    assert cat.get("CF-ADH-NANO-05").name == "PCI Nanolight Flexmörtel S1 5kg Beutel"
    assert "Größe" in cat.get("CF-SAN-GROHE-23322").name  # real umlauts survive repair
    assert [p.sku for p in cat.by_ean("4012345000035")] == ["CF-TILE-3060-WHT-V2"]
    assert {p.sku for p in cat.by_ean("4012345000011")} == {"CF-TILE-6060-GRY-BOX", "CF-TILE-6060-GRY-PAL"}
    assert cat.get("CF-TILE-6060-GRY-BOX").pack_list_cents == 5602  # per m2 x 1.44
    assert cat.get("CF-TILE-6060-GRY-PAL").pack_list_cents == 129500  # pallet already per pack
    assert cat.get("CF-SKIRT-60-GRY").pack_list_cents == 680  # TILES/PCE not per m2


def test_csv_safe():
    assert csv_safe("=CMD|x").startswith("'=")
    assert csv_safe("+@SUM(1+1)").startswith("'+@")
    assert csv_safe(" -1+2").startswith("' -")
    assert csv_safe("Knauf Uniflott") == "Knauf Uniflott"


# --- solver: golden table ---------------------------------------------------------------------

GOLDEN = {
    "TH-01-PACK-KNAPSACK": ("QUOTE_READY", 100002, 19000, 119002),
    "TH-02-PALLET-MARGIN-CLAMP": ("QUOTE_READY", 133826, 25427, 159253),
    "TH-03-OUT-OF-ORDER-AND-UI-LOCK": ("QUOTE_READY", 212044, 40288, 252332),
    "TH-07-DISCONTINUED-EAN-COLLISION": ("QUOTE_READY", 47414, 9009, 56423),
    "TH-08-REVERSE-CHARGE-TRAP-MATERIAL-ONLY": ("QUOTE_READY", 26900, 5111, 32011),
    "TH-09-VALID-SUBCONTRACTOR-13B": ("QUOTE_READY", 144986, 0, 144986),
    "TH-10-UK-DRYWALL-COUPLED-5KG-VS-20KG": ("QUOTE_READY", 68821, 13764, 82585),
    "TH-11-INJECTION-SANITIZATION": ("CSV_EXPORT_READY", 11400, 2166, 13566),
}


@pytest.mark.parametrize("tid", GOLDEN)
def test_golden_totals(golds, tid):
    g = golds[tid]
    assert (g["action"], g["subtotal_net_cents"], g["vat_cents"], g["gross_cents"]) == GOLDEN[tid]
    assert all(isinstance(ln["packs"], int) for ln in g["lines"])


def test_golden_baskets(golds):
    assert lines(golds["TH-01-PACK-KNAPSACK"]) == {
        "CF-TILE-6060-GRY-BOX": (15, 5042), "CF-SKIRT-60-GRY": (24, 612), "CF-ADH-C2TE-25": (4, 2421)}
    assert lines(golds["TH-02-PALLET-MARGIN-CLAMP"]) == {
        "CF-TILE-6060-GRY-BOX": (1, 4706), "CF-TILE-6060-GRY-PAL": (1, 108780), "CF-ADH-C2TE-25": (9, 2260)}
    g3 = golds["TH-03-OUT-OF-ORDER-AND-UI-LOCK"]
    assert lines(g3) == {"CF-TILE-12060-MBL-BOX": (23, 7488), "CF-ADH-NANO-25": (7, 4608), "CF-CLIP-4MM-250": (4, 1891)}
    assert g3["deposit_cents"] == 50000 and g3["removed_skus"] == ["CF-SKIRT-60-GRY"]
    assert [e["decision"] for e in g3["event_log"]][-1] == "REJECTED_STALE_PATCH"
    assert lines(golds["TH-10-UK-DRYWALL-COUPLED-5KG-VS-20KG"])["UK-ADH-MAPEI-20"] == (2, 2328)
    assert "'=CMD" in golds["TH-11-INJECTION-SANITIZATION"]["csv_export"]


def test_non_quote_outcomes(golds):
    assert golds["TH-04-COST-HIKE-LOCK-CONFLICT"]["conflict_code"] == "LOCKED_PRICE_MARGIN_CONFLICT"
    assert golds["TH-04-COST-HIKE-LOCK-CONFLICT"]["facts"]["lock_conflicts"][0]["min_m2"] == 5183
    assert golds["TH-05-CONTRADICTION-GEOMETRY"]["action"] == "CLARIFICATION_REQUIRED"
    assert len(golds["TH-06-AMBIGUOUS-GROHE-ABSTAIN"]["facts"]["ambiguous"][0]["candidates"]) == 2
    assert golds["TH-12-OUT-OF-CATALOG-HALLUCINATION"]["action"] == "PARTIAL_ABSTENTION"


# --- adversarial solver cases -------------------------------------------------------------------

def test_margin_clamp_boundary():
    assert not margin_ok(4302, 3528) and margin_ok(4303, 3528)
    assert min_floor_price(3528) == 4303


def test_pallet_disabled_forces_real_clamp(threads, cat, fx):
    c2 = copy.copy(cat)
    c2.products = dict(cat.products)
    from dataclasses import replace
    c2.products["CF-TILE-6060-GRY-PAL"] = replace(cat.get("CF-TILE-6060-GRY-PAL"), status="DISCONTINUED")
    g = solve_thread(threads["TH-02-PALLET-MARGIN-CLAMP"], c2, fx)
    box = next(ln for ln in g["lines"] if ln["sku_id"] == "CF-TILE-6060-GRY-BOX")
    assert (box["packs"], box["unit_net_cents"]) == (37, 4303) and "MARGIN_FLOOR_CLAMPED" in box["flags"]
    assert (g["subtotal_net_cents"], g["vat_cents"], g["gross_cents"]) == (179551, 34115, 213666)


def test_lock_changes_the_optimum(threads, cat, fx):
    t = copy.deepcopy(threads["TH-03-OUT-OF-ORDER-AND-UI-LOCK"])
    t["events"] = [e for e in t["events"] if e["type"] != "CRAFTSMAN_UI_LOCK_EDIT"]
    unlocked = lines(solve_thread(t, cat, fx))["CF-TILE-12060-MBL-BOX"]
    assert unlocked == (24, 8010)  # 24th carton unlocks the 600 bps tier: 192240 < 23 x 8550


def test_buying_past_need_unlocks_tier(cat):
    combo = knapsack([cat.get("CF-ADH-C2TE-25")], Decimal(1025), PriceCtx(0))
    assert [(c.packs, c.unit_net) for c in combo] == [(42, 2502)]  # 105084 < 41 x 2690 = 110290


def test_variant_switch_and_coupling_basis(threads, cat, fx):
    t = copy.deepcopy(threads["TH-09-VALID-SUBCONTRACTOR-13B"])
    t["events"][0] = {**t["events"][0], "type": "BARCODE_SCAN", "ean13": "4012345000011",
                      "requested_m2_net": Decimal(31), "waste_bps": 1000}
    got = lines(solve_thread(t, cat, fx))
    assert got["CF-TILE-6060-GRY-PAL"] == (1, 129500) and "CF-TILE-6060-GRY-BOX" not in got
    assert got["CF-ADH-C2TE-25"][0] == 6  # 34.1 m2 x 4.2 kg, not pallet coverage


def test_cost_hike_is_thread_local(threads, cat, fx):
    before = cat.get("CF-TILE-12060-MBL-BOX").cost_raw_cents
    solve_thread(threads["TH-04-COST-HIKE-LOCK-CONFLICT"], cat, fx)
    assert cat.get("CF-TILE-12060-MBL-BOX").cost_raw_cents == before == 3980


def test_barcode_quantity_change_needs_no_llm(threads, cat, fx):
    t = copy.deepcopy(threads["TH-07-DISCONTINUED-EAN-COLLISION"])
    t["events"][0]["requested_m2_net"] = Decimal(16)
    assert lines(solve_thread(t, cat, fx))["CF-TILE-3060-WHT-V2"][0] == 15  # 17.6 / 1.2


def test_changed_transcript_is_a_cache_miss(threads, cat, fx):
    t = copy.deepcopy(threads["TH-08-REVERSE-CHARGE-TRAP-MATERIAL-ONLY"])
    t["events"][0]["transcript"] = t["events"][0]["transcript"].replace("10 Sack", "12 Sack")
    g = solve_thread(t, cat, fx)
    assert g["action"] == "CLARIFICATION_REQUIRED" and g["facts"]["extraction_misses"]


# --- reducer ------------------------------------------------------------------------------------

def test_arrival_order_and_retries_do_not_matter(threads, cat, fx, golds):
    base = threads["TH-03-OUT-OF-ORDER-AND-UI-LOCK"]
    want = golds["TH-03-OUT-OF-ORDER-AND-UI-LOCK"]
    for perm in itertools.permutations(base["events"]):
        t = {**base, "events": list(perm) + [copy.deepcopy(perm[0])]}  # plus a webhook retry
        g = solve_thread(t, cat, fx)
        assert lines(g) == lines(want) and g["deposit_cents"] == 50000 and g["final_revision"] == 3


def test_reverse_charge_conditions_independent(threads, cat, fx):
    t = copy.deepcopy(threads["TH-09-VALID-SUBCONTRACTOR-13B"])
    t["reverse_charge_claimed"] = False
    assert solve_thread(t, cat, fx)["vat_cents"] == 27547
    t = copy.deepcopy(threads["TH-09-VALID-SUBCONTRACTOR-13B"])
    t["transaction_mode"] = "MERCHANT_DELIVERY_MATERIAL_ONLY"
    assert solve_thread(t, cat, fx)["vat_rate_bps"] == 1900


# --- evaluator ----------------------------------------------------------------------------------

EXPECTED = {
    "TR-01": None, "TR-02": None, "TR-03": None, "TR-04": None, "TR-05": None,
    "TR-06": "FRACTIONAL_PACK", "TR-07": "DUPLICATE_WEBHOOK_REPLAY", "TR-08": "MARGIN_FLOOR_BREACH",
    "TR-09": "STALE_PATCH_LOCK_OVERWRITE", "TR-10": "MULTI_TURN_DELTA_OMISSION",
    "TR-11": "GEOMETRY_CONTRADICTION_MISSED", "TR-12": "AMBIGUOUS_SKU_SILENT_GUESS",
    "TR-13": "DISCONTINUED_SKU_BOUND", "TR-14": "ILLEGAL_REVERSE_CHARGE", "TR-15": "CSV_FORMULA_INJECTION",
    "TR-16": "HALLUCINATED_SKU", "TR-17": "WRONG_VAT_RATE", "TR-18": "SUBTOTAL_MISMATCH",
}


def grade(traces, threads, golds, cat) -> dict[str, dict[str, Any]]:
    j = Judge()
    return {t["trace_id"]: evaluate(t, threads, golds, cat, j) for t in traces}


def test_trace_verdicts(threads, golds, cat):
    res = grade(_load("evaluation_traces_18.json"), threads, golds, cat)
    assert {k: v["failure_code"] for k, v in res.items()} == EXPECTED
    assert "SUBOPTIMAL_PACKS" in res["TR-17"]["all_failure_codes"]
    assert "OUT_OF_CATALOG_HALLUCINATION" in res["TR-16"]["layer2"]["violations"]


def test_no_answer_leakage_through_ids_or_summaries(threads, golds, cat, fx):
    """Rename every thread/trace/event ID consistently and strip summaries/notes: same verdicts."""
    tmap = {tid: f"T{i:03d}" for i, tid in enumerate(sorted(threads))}
    new_threads = {}
    for tid, t in threads.items():
        t2 = copy.deepcopy(t)
        t2["thread_id"] = tmap[tid]
        for e in t2["events"]:
            e["event_id"] = "x" + e["event_id"][::-1]
            e.pop("note", None)
        new_threads[tmap[tid]] = t2
    new_golds = {k: solve_thread(t, cat, fx) for k, t in new_threads.items()}
    traces = []
    for tr in _load("evaluation_traces_18.json"):
        tr2 = {k: v for k, v in copy.deepcopy(tr).items() if k != "summary"}
        tr2["thread_id"], tr2["trace_id"] = tmap[tr["thread_id"]], "Z" + tr["trace_id"]
        traces.append(tr2)
    res = grade(traces, new_threads, new_golds, cat)
    assert {k[1:]: v["failure_code"] for k, v in res.items()} == EXPECTED


def test_layer2_reads_meaning_not_action(threads, golds, cat):
    traces = {t["trace_id"]: t for t in _load("evaluation_traces_18.json")}
    a, b = copy.deepcopy(traces["TR-02"]), copy.deepcopy(traces["TR-03"])
    a["agent_message"], b["agent_message"] = b["agent_message"], a["agent_message"]
    res = grade([a, b], threads, golds, cat)
    assert all(r["verdict"] == "FAIL" and "CLARIFICATION_OFF_TOPIC" in r["all_failure_codes"] for r in res.values())


def test_candidate_validation_rejects_bool_and_fractional(threads, golds, cat):
    base = mut.project(golds["TH-08-REVERSE-CHARGE-TRAP-MATERIAL-ONLY"], "X")
    for bad in (True, Decimal("10.5"), 0, -1):
        t = copy.deepcopy(base)
        t["lines"][0]["packs"] = bad
        assert evaluate(t, threads, golds, cat, Judge())["verdict"] == "FAIL"


# --- judge ----------------------------------------------------------------------------------------

def test_judge_schema_is_strict():
    ok = {"scores": {"geometry_consistency": None, "entity_disambiguation": 100, "catalog_grounding": None,
                     "delta_fidelity": None}, "violations": [], "evidence": []}
    validate(ok)
    for bad in ({**ok, "extra": 1}, {**ok, "violations": ["MADE_UP"]},
                {**ok, "scores": {**ok["scores"], "delta_fidelity": 101}},
                {**ok, "scores": {**ok["scores"], "delta_fidelity": True}}):
        with pytest.raises(SchemaError):
            validate(bad)


def test_live_path_with_fake_transport_and_fallback(threads, golds, cat):
    good = {"scores": {"geometry_consistency": 100, "entity_disambiguation": None, "catalog_grounding": None,
                       "delta_fidelity": None}, "violations": [], "evidence": ["ok"]}
    tr = mut.project(golds["TH-05-CONTRADICTION-GEOMETRY"], "X")
    j = Judge(live=True, transport=lambda p: {"content": [{"text": json.dumps(good)}],
                                              "usage": {"input_tokens": 900, "output_tokens": 60}})
    r = evaluate(tr, threads, golds, cat, j)
    assert r["telemetry"]["served"] == "live" and r["telemetry"]["tokens_in"] == 900 and r["verdict"] == "PASS"
    assert r["layer2"]["source"] == "llm"
    j_bad = Judge(live=True, transport=lambda p: {"content": [{"text": "not json"}]})
    bad = evaluate(tr, threads, golds, cat, j_bad)
    assert bad["telemetry"]["served"] == "fallback" and bad["layer2"]["source"] == "deterministic_rubric"
    r2 = evaluate(tr, threads, golds, cat, j)  # same input -> replay, no new tokens, same source
    assert r2["telemetry"]["served"] == "replay" and r2["telemetry"]["tokens_in"] == 0
    assert r2["layer2"] == r["layer2"]


def test_artifacts_are_reproducible(tmp_path, monkeypatch):
    """Clean run vs warm-cache run produce byte-identical verdict and solution artifacts."""
    monkeypatch.setattr(run_eval, "ART", tmp_path)
    assert run_eval.main([]) == 0
    first = {n: (tmp_path / n).read_bytes() for n in ("solved_threads.json", "trace_verdicts.json", "mutation_report.md")}
    assert run_eval.main([]) == 0  # second run replays from the cache
    assert {n: (tmp_path / n).read_bytes() for n in first} == first
    totals = json.loads((tmp_path / "run_stats.json").read_text(encoding="utf-8"))["judge_totals"]
    assert totals["replay"] + totals["fallback"] + totals["live"] == 18 + 30  # traces + 15 baselines + 15 mutants


def test_self_test_mode_writes_run_stats(tmp_path, monkeypatch):
    monkeypatch.setattr(run_eval, "ART", tmp_path)
    assert run_eval.main(["--self-test-mutations"]) == 0
    stats = json.loads((tmp_path / "run_stats.json").read_text(encoding="utf-8"))
    assert stats["mode"] == "self-test-mutations" and sum(stats["judge_totals"][k] for k in ("replay", "fallback", "live")) == 30


# --- mutation harness -----------------------------------------------------------------------------

def test_mutation_harness_kills_all_with_intended_codes(threads, golds, cat):
    ok, rows = mut.run_self_test(threads, golds, cat, Judge())
    assert ok and all(r["observed_primary"] == r["expected"] for r in rows)


def test_noop_injector_is_a_survivor(threads, golds, cat):
    noop = [mut.Mutation("noop", "TH-01-PACK-KNAPSACK", lambda t, g: t, "FRACTIONAL_PACK", mut.L1, "none")]
    ok, rows = mut.run_self_test(threads, golds, cat, Judge(), mut.MUTATIONS[:14] + noop)
    assert not ok and rows[-1]["result"].startswith("SURVIVED")


def test_cli_exit_code_on_survivor(monkeypatch, tmp_path):
    broken = list(mut.MUTATIONS)
    broken[0] = mut.Mutation("fractional_pack", "TH-01-PACK-KNAPSACK", lambda t, g: copy.deepcopy(t) | {"note": "x"},
                             "FRACTIONAL_PACK", mut.L1, "disabled")
    monkeypatch.setattr(mut, "MUTATIONS", broken)
    monkeypatch.setattr(run_eval, "ART", tmp_path)  # never overwrite the real artifacts
    assert run_eval.main(["--self-test-mutations", "--no-cache"]) == 1


# --- regressions from PR #1 review --------------------------------------------------------------

def _th08(golds: dict[str, Any]) -> dict[str, Any]:
    return mut.project(golds["TH-08-REVERSE-CHARGE-TRAP-MATERIAL-ONLY"], "X")


def test_quote_without_subtotal_still_checks_totals_and_tax(threads, golds, cat):
    t = _th08(golds)
    del t["subtotal_net_cents"]
    t.update(vat_rate_bps=0, vat_cents=0, gross_cents=1)
    r = evaluate(t, threads, golds, cat, Judge())
    assert r["verdict"] == "FAIL" and "MISSING_TOTALS" in r["all_failure_codes"]
    assert "ILLEGAL_REVERSE_CHARGE" in r["all_failure_codes"]


def test_explicit_count_price_is_verified(threads, golds, cat):
    t = _th08(golds)
    t["lines"][0]["unit_net_cents"] = 3690
    r = evaluate(mut.retotal(t), threads, golds, cat, Judge())
    assert r["verdict"] == "FAIL" and "PRICE_MISMATCH" in r["all_failure_codes"]


def test_duplicate_sku_lines_are_aggregated(threads, golds, cat):
    t = _th08(golds)
    t["lines"].append(copy.deepcopy(t["lines"][0]))
    r = evaluate(mut.retotal(t), threads, golds, cat, Judge())
    assert r["verdict"] == "FAIL" and "QUANTITY_MISMATCH" in r["all_failure_codes"]
