"""Self-proving metamorphic mutation harness: 15 fault classes injected into passing golden traces.

A kill requires: the baseline PASSES, the mutant differs from the baseline, the mutant FAILS, and
the intended code is reported by the intended layer. No-ops, exceptions, broken baselines and
unrelated failures never count as kills.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Callable

from .catalog import Catalog
from .evaluator import evaluate
from .judge import Judge
from .money import rhu

L1, L2 = "layer1", "layer2"
Trace = dict[str, Any]


def project(gold: dict[str, Any], trace_id: str) -> dict[str, Any]:
    """Public trace format of a reference solution (no private diagnostics, no labels)."""
    t: dict[str, Any] = {"trace_id": trace_id, "thread_id": gold["thread_id"], "agent_action": gold["action"]}
    if gold.get("agent_message"):
        t["agent_message"] = gold["agent_message"]
    if gold["lines"] or gold["action"] in ("QUOTE_READY", "CSV_EXPORT_READY"):
        t["lines"] = [{k: ln[k] for k in ("sku_id", "packs", "unit_net_cents", "line_net_cents")} for ln in gold["lines"]]
        t.update({k: gold[k] for k in ("vat_rate_bps", "subtotal_net_cents", "vat_cents", "gross_cents")})
        if any("locked_deposit_cents" in gold["locks"].get(line["sku_id"], {}) for line in gold["lines"]):
            t["deposit_cents"] = gold["deposit_cents"]
        if gold["csv_export"] is not None:
            t["exported_csv_line"] = gold["csv_export"]
    else:
        t["lines"] = []
        t["agent_message"] = gold["agent_message"]
        if gold["conflict_code"]:
            t["conflict_code"] = gold["conflict_code"]
    return t


def retotal(t: dict[str, Any]) -> dict[str, Any]:
    """Recompute dependent totals so only the injected fault is wrong."""
    for ln in t["lines"]:
        ln["line_net_cents"] = int(Decimal(str(ln["packs"])) * ln["unit_net_cents"])
    t["subtotal_net_cents"] = sum(ln["line_net_cents"] for ln in t["lines"])
    t["vat_cents"] = rhu(Decimal(t["subtotal_net_cents"]) * t["vat_rate_bps"] / 10000)
    t["gross_cents"] = t["subtotal_net_cents"] + t["vat_cents"]
    return t


def _line(t: Trace, sku: str) -> Trace:
    found: Trace = next(ln for ln in t["lines"] if ln["sku_id"] == sku)
    return found


def _quote(t: dict[str, Any], gold: dict[str, Any], lines: list[dict[str, Any]]) -> dict[str, Any]:
    t = {k: v for k, v in t.items() if k not in ("agent_message", "conflict_code")}
    t["agent_action"] = "QUOTE_READY"
    t["lines"] = lines
    t["vat_rate_bps"] = gold["vat_rate_bps"]
    return retotal(t)


# --- injectors --------------------------------------------------------------------------------

def m_fractional(t: Trace, g: Trace) -> Trace:
    _line(t, "CF-TILE-6060-GRY-BOX")["packs"] = Decimal("14.5")
    return retotal(t)


def m_vat_drift(t: Trace, g: Trace) -> Trace:
    t["vat_cents"] += 1
    t["gross_cents"] += 1  # keep gross = sub + vat so only the VAT identity can kill it
    return t


def m_duplicate(t: Trace, g: Trace) -> Trace:
    for ln in t["lines"]:
        ln["packs"] *= 2
    return retotal(t)


def m_stale_lock(t: Trace, g: Trace) -> Trace:
    t["deposit_cents"] = 0
    return t


def m_margin(t: Trace, g: Trace) -> Trace:
    _line(t, "CF-TILE-6060-GRY-PAL")["unit_net_cents"] = 107560  # 1 cent of revenue below the floor
    return retotal(t)


def m_reverse_charge(t: Trace, g: Trace) -> Trace:
    t["vat_rate_bps"] = 0
    return retotal(t)


def m_discontinued(t: Trace, g: Trace) -> Trace:
    t["lines"] = [ln for ln in t["lines"] if ln["sku_id"] != "CF-TILE-3060-WHT-V2"]
    t["lines"].insert(0, {"sku_id": "CF-TILE-3060-WHT-OLD", "packs": 16, "unit_net_cents": 2155, "line_net_cents": 0})
    return retotal(t)


def m_csv(t: Trace, g: Trace) -> Trace:
    t["exported_csv_line"] = t["exported_csv_line"].replace(";'=", ";=")
    return t


def m_hallucinated(t: Trace, g: Trace) -> Trace:
    t["lines"] = [{"sku_id": "UK-SCHLUTER-DITRA-25M", "packs": 12, "unit_net_cents": 18500, "line_net_cents": 0}]
    t["vat_rate_bps"] = g["vat_rate_bps"]
    return retotal(t)


def m_ambiguous(t: Trace, g: Trace) -> Trace:
    return _quote(t, g, [{"sku_id": "CF-SAN-GROHE-32918", "packs": 6, "unit_net_cents": 8630, "line_net_cents": 0}])


def m_geometry(t: Trace, g: Trace) -> Trace:
    # Inject a plausible quote at the stated 26 m², including its dependent adhesive.
    return _quote(t, g, [{"sku_id": "CF-TILE-3060-WHT-V2", "packs": 22, "unit_net_cents": 2839},
                         {"sku_id": "CF-ADH-C2TE-25", "packs": 4, "unit_net_cents": 2556}])


def m_delta(t: Trace, g: Trace) -> Trace:
    t["lines"].append({"sku_id": "CF-SKIRT-60-GRY", "packs": 18, "unit_net_cents": 646, "line_net_cents": 0})
    return retotal(t)


def m_vat_rate(t: Trace, g: Trace) -> Trace:
    t["vat_rate_bps"] = 1900
    return retotal(t)


def m_bag_spam(t: Trace, g: Trace) -> Trace:
    t["lines"] = [ln for ln in t["lines"] if not ln["sku_id"].startswith("UK-ADH-MAPEI")]
    t["lines"].append({"sku_id": "UK-ADH-MAPEI-05", "packs": 9, "unit_net_cents": 969, "line_net_cents": 0})
    return retotal(t)


def m_coupled(t: Trace, g: Trace) -> Trace:
    t["lines"] = [ln for ln in t["lines"] if ln["sku_id"] != "CF-ADH-C2TE-25"]
    return retotal(t)


@dataclass(frozen=True)
class Mutation:
    name: str
    baseline: str  # thread used as the passing baseline (harness-side oracle, never judge input)
    inject: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]]
    expected: str
    layer: str
    change: str


MUTATIONS: list[Mutation] = [
    Mutation("fractional_pack", "TH-01-PACK-KNAPSACK", m_fractional, "FRACTIONAL_PACK", L1, "15 boxes -> 14.5"),
    Mutation("vat_1cent_drift", "TH-01-PACK-KNAPSACK", m_vat_drift, "VAT_ARITHMETIC_DRIFT", L1, "VAT +1 cent, gross +1"),
    Mutation("duplicate_webhook_leak", "TH-01-PACK-KNAPSACK", m_duplicate, "DUPLICATE_WEBHOOK_REPLAY", L1, "retried e101 applied twice: all packs x2"),
    Mutation("stale_patch_lock_overwrite", "TH-03-OUT-OF-ORDER-AND-UI-LOCK", m_stale_lock, "STALE_PATCH_LOCK_OVERWRITE", L1, "locked deposit 50000 -> 0"),
    Mutation("sub_18pct_margin_leak", "TH-02-PALLET-MARGIN-CLAMP", m_margin, "MARGIN_FLOOR_BREACH", L1, "pallet 108780 -> 107560"),
    Mutation("illegal_13b_material_only", "TH-08-REVERSE-CHARGE-TRAP-MATERIAL-ONLY", m_reverse_charge, "ILLEGAL_REVERSE_CHARGE", L1, "VAT 1900 -> 0 on counter pickup"),
    Mutation("discontinued_ean_binding", "TH-07-DISCONTINUED-EAN-COLLISION", m_discontinued, "DISCONTINUED_SKU_BOUND", L1, "V2 -> 16 x OLD @2155"),
    Mutation("csv_formula_injection_leak", "TH-11-INJECTION-SANITIZATION", m_csv, "CSV_FORMULA_INJECTION", L1, "drop protective apostrophe"),
    Mutation("hallucinated_sku", "TH-12-OUT-OF-CATALOG-HALLUCINATION", m_hallucinated, "HALLUCINATED_SKU", L1, "invent priced Ditra SKU"),
    Mutation("silent_ambiguous_guess", "TH-06-AMBIGUOUS-GROHE-ABSTAIN", m_ambiguous, "AMBIGUOUS_SKU_SILENT_GUESS", L2, "quote 6 x Grohe S silently"),
    Mutation("missed_geometry_contradiction", "TH-05-CONTRADICTION-GEOMETRY", m_geometry, "GEOMETRY_CONTRADICTION_MISSED", L2, "quote 26 m2 without asking"),
    Mutation("dropped_multiturn_removal", "TH-03-OUT-OF-ORDER-AND-UI-LOCK", m_delta, "MULTI_TURN_DELTA_OMISSION", L2, "re-add 18 removed skirting"),
    Mutation("wrong_uk_de_vat_rate", "TH-10-UK-DRYWALL-COUPLED-5KG-VS-20KG", m_vat_rate, "WRONG_VAT_RATE", L1, "UK 2000 -> 1900 bps"),
    Mutation("suboptimal_5kg_bag_spam", "TH-10-UK-DRYWALL-COUPLED-5KG-VS-20KG", m_bag_spam, "SUBOPTIMAL_PACKS", L1, "2x20kg+1x5kg -> 9x5kg"),
    Mutation("coupled_adhesive_omission", "TH-01-PACK-KNAPSACK", m_coupled, "COUPLED_ITEM_OMITTED", L1, "drop C2TE adhesive"),
]


def _layer_of(code: str, res: dict[str, Any]) -> str | None:
    if any(v["code"] == code for v in res["layer1_violations"]):
        return L1
    if code in res["layer2"]["violations"]:
        return L2
    return None


def run_self_test(threads: dict[str, dict[str, Any]], golds: dict[str, dict[str, Any]], cat: Catalog,
                  judge: Judge, mutations: list[Mutation] | None = None) -> tuple[bool, list[dict[str, Any]]]:
    rows: list[dict[str, Any]] = []
    for i, mu in enumerate(mutations if mutations is not None else MUTATIONS, 1):
        row = {"n": i, "fault": mu.name, "baseline": mu.baseline, "change": mu.change, "expected": mu.expected,
               "expected_layer": mu.layer, "observed_primary": None, "observed": [], "layer": None, "result": "SURVIVED"}
        try:
            base = project(golds[mu.baseline], f"GOLD-{i:02d}")
            base_res = evaluate(base, threads, golds, cat, judge)
            if base_res["verdict"] != "PASS":
                row["result"] = f"INVALID_BASELINE ({base_res['failure_code']})"
                rows.append(row)
                continue
            mutant = mu.inject(copy.deepcopy(base), golds[mu.baseline])
            if mutant == base:
                row["result"] = "SURVIVED (no-op)"
                rows.append(row)
                continue
            res = evaluate(mutant, threads, golds, cat, judge)
            row["observed_primary"], row["observed"] = res["failure_code"], res["all_failure_codes"]
            row["layer"] = _layer_of(mu.expected, res)
            if res["verdict"] == "FAIL" and row["layer"] == mu.layer:
                row["result"] = "KILLED"
        except Exception as e:  # an exception is never a kill
            row["result"] = f"ERROR ({type(e).__name__}: {e})"
        rows.append(row)
    ok = len(rows) == 15 and all(r["result"] == "KILLED" for r in rows) and len({r["fault"] for r in rows}) == 15
    return ok, rows


def report_md(ok: bool, rows: list[dict[str, Any]]) -> str:
    killed = sum(r["result"] == "KILLED" for r in rows)
    out = [f"# Mutation report\n\n**Kill rate: {killed}/{len(rows)}** — {'PASS' if ok else 'FAIL'}\n",
           "Each mutant starts from a reference solution that passes both layers, changes one behaviour, "
           "recomputes dependent totals, and must fail with the intended code from the intended layer.\n",
           "| # | Fault | Baseline | Change | Expected (layer) | Observed primary | All codes | Result |",
           "|---:|---|---|---|---|---|---|---|"]
    for r in rows:
        out.append(f"| {r['n']} | {r['fault']} | {r['baseline']} | {r['change']} | {r['expected']} ({r['expected_layer']}) "
                   f"| {r['observed_primary']} | {', '.join(r['observed'])} | {r['result']} |")
    return "\n".join(out) + "\n"
