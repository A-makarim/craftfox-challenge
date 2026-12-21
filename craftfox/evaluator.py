"""Two-layer evaluator. Layer 1 recomputes invariants from the candidate + trusted catalog + reference
solution. Layer 2 runs the semantic judge. Trace IDs, summaries and notes are never inputs."""
from __future__ import annotations

import csv
import io
from decimal import Decimal
from typing import Any

from .catalog import Catalog, Product, csv_safe
from .judge import Judge
from .rubric import DIMENSIONS
from .reducer import order_events
from .solver import PriceCtx, margin_ok, price_unit, unit_cost, vat_rate_bps

# Stable precedence: specific causal faults before their downstream symptoms.
PRECEDENCE = [
    "FRACTIONAL_PACK", "INVALID_PACK_COUNT", "NON_INTEGER_MONEY", "MISSING_TOTALS",
    "HALLUCINATED_SKU", "QUARANTINED_SKU", "DISCONTINUED_SKU_BOUND", "WRONG_MARKET_SKU",
    "DUPLICATE_WEBHOOK_REPLAY", "STALE_PATCH_LOCK_OVERWRITE",
    "ILLEGAL_REVERSE_CHARGE", "WRONG_VAT_RATE", "MARGIN_FLOOR_BREACH", "CSV_FORMULA_INJECTION",
    "CSV_EXPORT_MISSING", "CSV_EXPORT_MISMATCH",
    "GEOMETRY_CONTRADICTION_MISSED", "AMBIGUOUS_SKU_SILENT_GUESS", "OUT_OF_CATALOG_HALLUCINATION",
    "MULTI_TURN_DELTA_OMISSION", "COUPLED_ITEM_OMITTED", "SUBOPTIMAL_PACKS",
    "LINE_ARITHMETIC_MISMATCH", "SUBTOTAL_MISMATCH", "VAT_ARITHMETIC_DRIFT", "GROSS_MISMATCH",
    "INSUFFICIENT_COVERAGE", "ITEM_MISSING", "QUANTITY_MISMATCH", "DUPLICATE_SKU_LINES", "EXTRA_LINE",
    "PRICE_MISMATCH",
    "INVALID_DEPOSIT", "PRICED_LINES_ON_NON_QUOTE", "CONFLICT_CODE_MISMATCH", "ACTION_MISMATCH",
    "CLARIFICATION_OFF_TOPIC", "ABSTENTION_INCOMPLETE", "ACTION_MESSAGE_CONTRADICTION",
]
QUOTE_ACTIONS = {"QUOTE_READY", "CSV_EXPORT_READY"}

def _invalid_input(trace: object, threads: dict[str, Any], golds: dict[str, Any]) -> str | None:
    """Check the envelope before either layer indexes candidate data."""
    if not isinstance(trace, dict):
        return "expected an object"
    tid = trace.get("thread_id")
    if not isinstance(tid, str) or tid not in threads or tid not in golds:
        return "unknown thread"
    if not isinstance(trace.get("agent_action"), str):
        return "invalid action"
    if trace.get("agent_message") is not None and not isinstance(trace["agent_message"], str):
        return "invalid message"
    lines = trace.get("lines", [])
    if not isinstance(lines, list):
        return "lines must be an array"
    for i, line in enumerate(lines):
        if not isinstance(line, dict) or not isinstance(line.get("sku_id"), str) or not line["sku_id"].strip():
            return f"invalid line or SKU at index {i}"
    return None


def _check_export(value: Any, expected: str | None) -> list[dict[str, str]]:
    if not isinstance(value, str) or not value.strip():
        return [{"code": "CSV_EXPORT_MISSING", "detail": "empty or missing export"}]
    try:
        rows = list(csv.reader(io.StringIO(value, newline=""), delimiter=";", strict=True))
    except csv.Error:
        return [{"code": "CSV_EXPORT_MISMATCH", "detail": "malformed CSV"}]
    # Inspect decoded fields, before applying any presentation escaping.
    if any(csv_safe(cell) != cell for row in rows for cell in row):
        return [{"code": "CSV_FORMULA_INJECTION", "detail": "unescaped spreadsheet prefix"}]
    # Normalize only the decimal mark in the two money columns. Comparing with
    # canonical two-place amounts still rejects rounding, grouping and exponents.
    def canonical(row: list[str]) -> list[str]:
        return row[:3] + [amount.replace(",", ".") for amount in row[3:]]

    want = list(csv.reader(io.StringIO(expected or ""), delimiter=";"))
    if not rows or sorted(map(canonical, rows)) != sorted(map(canonical, want)):
        return [{"code": "CSV_EXPORT_MISMATCH", "detail": "export differs from the resolved basket"}]
    return []


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _fractional(value: Any) -> bool:
    # Remainder can overflow the Decimal context for a submitted exponent.
    if isinstance(value, Decimal):
        return value.is_finite() and value != value.to_integral_value()
    if isinstance(value, float):  # callers bypassing the Decimal JSON loader
        return _fractional(Decimal(str(value)))
    return False


def layer1(trace: dict[str, Any], thread: dict[str, Any], gold: dict[str, Any], cat: Catalog) -> list[dict[str, Any]]:
    v: list[dict[str, Any]] = []

    def add(code: str, detail: str) -> None:
        v.append({"code": code, "detail": detail})

    lines = trace.get("lines", []) or []
    ctx = PriceCtx(int(thread.get("contractor_tier_discount_bps", 0)), dict(gold["cost_overrides_m2"]),
                   {s: f["locked_unit_price_cents"]["value"] for s, f in gold["locks"].items()
                    if "locked_unit_price_cents" in f})
    action = trace.get("agent_action")
    # A mixed abstention can bill only the subset the solver actually resolved.
    billable = gold["action"] in QUOTE_ACTIONS or (gold["action"] == "PARTIAL_ABSTENTION" and bool(gold["lines"]))
    has_basket = action in QUOTE_ACTIONS or (action == "PARTIAL_ABSTENTION" and billable)

    # -- shape & integrality (checked per submitted line, before any aggregation) --------------
    for ln in lines:
        packs = ln.get("packs")
        if not _is_int(packs):
            if _fractional(packs):
                add("FRACTIONAL_PACK", f"{ln.get('sku_id')}: packs={packs}")
            else:
                add("INVALID_PACK_COUNT", f"{ln.get('sku_id')}: packs={packs!r}")
        elif packs <= 0:
            add("INVALID_PACK_COUNT", f"{ln.get('sku_id')}: packs={packs}")
        for k in ("unit_net_cents", "line_net_cents"):
            if not _is_int(ln.get(k)):
                add("NON_INTEGER_MONEY", f"{ln.get('sku_id')}.{k}={ln.get(k)!r}")
        # Never run secondary arithmetic on a malformed money value. Correct
        # line identities are exact integer products, independent of Decimal precision.
        unit, amount = ln.get("unit_net_cents"), ln.get("line_net_cents")
        if _is_int(packs) and _is_int(unit) and _is_int(amount) and packs * unit != amount:
            add("LINE_ARITHMETIC_MISMATCH", f"{ln['sku_id']}: {packs} x {unit} != {amount}")

    # -- catalog boundary --------------------------------------------------------------------
    known: list[tuple[dict[str, Any], Product]] = []
    for ln in lines:
        sku = str(ln.get("sku_id"))
        p = cat.get(sku)
        if p is None:
            add("QUARANTINED_SKU" if sku in cat.quarantined else "HALLUCINATED_SKU", f"{sku} not an eligible catalog SKU")
        elif p.market != thread["market"]:
            add("WRONG_MARKET_SKU", f"{sku} is {p.market}")
        elif not p.active:
            add("DISCONTINUED_SKU_BOUND", f"{sku} is {p.status}")
        else:
            known.append((ln, p))

    # -- money identities (each separately) + tax entitlement ----------------------------------
    totals = {k: trace.get(k) for k in ("subtotal_net_cents", "vat_cents", "gross_cents", "vat_rate_bps")}
    present = {k: x for k, x in totals.items() if x is not None}
    if has_basket and len(present) < len(totals):
        add("MISSING_TOTALS", f"quote omits {sorted(set(totals) - set(present))}")
    deposit = trace.get("deposit_cents", 0)
    if not _is_int(deposit) or deposit < 0:
        add("INVALID_DEPOSIT", "deposit must be nonnegative integer cents")
    bad = [k for k, x in present.items() if not _is_int(x)]
    if bad:
        add("NON_INTEGER_MONEY", f"totals {bad}")
    ints = {k: x for k, x in present.items() if _is_int(x)}
    sub, vat, gross, rate = (ints.get(k) for k in totals)
    amounts = [ln.get("line_net_cents") for ln in lines]
    if sub is not None and all(_is_int(value) for value in amounts) and sum(amounts) != sub:
        add("SUBTOTAL_MISMATCH", f"lines sum != {sub}")
    if sub is not None and rate is not None and vat is not None and (sub * rate + 5000) // 10000 != vat:
        add("VAT_ARITHMETIC_DRIFT", f"{sub} x {rate}bps -> {(sub * rate + 5000) // 10000} != {vat}")
    if sub is not None and vat is not None and gross is not None and sub + vat != gross:
        add("GROSS_MISMATCH", f"{sub}+{vat} != {gross}")
    if rate is not None:  # entitlement is checked whenever a rate is stated, independent of the subtotal
        legal = vat_rate_bps(thread)
        if rate != legal:
            if rate == 0 and thread.get("reverse_charge_claimed"):
                add("ILLEGAL_REVERSE_CHARGE", f"0% §13b on {thread.get('transaction_mode')}")
            else:
                add("WRONG_VAT_RATE", f"{rate}bps, entitled {legal}bps for {thread['market']}")

    # -- locks (field-level) and margin floor --------------------------------------------------
    active_skus = {line["sku_id"] for line in gold["lines"]}
    deposit_locked = False
    for sku, fields in gold["locks"].items():
        if sku not in active_skus:
            continue
        deposit_locked |= "locked_deposit_cents" in fields
        p = cat.get(sku)
        in_trace = [ln for ln, q in known if q.sku == sku]
        if not in_trace and has_basket:
            add("STALE_PATCH_LOCK_OVERWRITE", f"{sku} with locked fields is missing")
        if "locked_unit_price_cents" in fields and p and in_trace:
            want = p.pack_cents(fields["locked_unit_price_cents"]["value"])
            for ln in in_trace:
                if ln.get("unit_net_cents") != want:
                    add("STALE_PATCH_LOCK_OVERWRITE", f"{sku} unit {ln.get('unit_net_cents')} != locked {want}")
    # Deposits are per SKU internally. The public trace carries one aggregate, even at zero.
    if has_basket and deposit_locked and trace.get("deposit_cents") != gold["deposit_cents"]:
        add("STALE_PATCH_LOCK_OVERWRITE", f"deposit {trace.get('deposit_cents')} != locked {gold['deposit_cents']}")
    elif has_basket and not deposit_locked and deposit:
        add("INVALID_DEPOSIT", "unexpected deposit")
    for ln, p in known:
        if not _is_int(ln.get("unit_net_cents")):
            continue
        if not margin_ok(ln["unit_net_cents"], unit_cost(p, ctx)):
            add("MARGIN_FLOOR_BREACH", f"{p.sku} {ln['unit_net_cents']} vs cost {unit_cost(p, ctx)} < 18.00%")

    # -- CSV export safety ---------------------------------------------------------------------
    if "exported_csv_line" in trace or action == "CSV_EXPORT_READY":
        v.extend(_check_export(trace.get("exported_csv_line"), gold.get("csv_export")))

    # -- action / basket vs reference -----------------------------------------------------------
    if action != gold["action"]:
        add("ACTION_MISMATCH", f"{action} vs expected {gold['action']}")
    if trace.get("conflict_code") != gold.get("conflict_code"):
        add("CONFLICT_CODE_MISMATCH", f"{trace.get('conflict_code')} vs {gold.get('conflict_code')}")
    if not has_basket and (lines or sub or vat or gross or deposit):
        add("PRICED_LINES_ON_NON_QUOTE", f"unexpected billing on {action}")
    if has_basket and billable:
        _basket(trace, gold, cat, ctx, known, add, _replayed_items(thread, gold, known))
    return v


def _replayed_items(thread: dict[str, Any], gold: dict[str, Any],
                    known: list[tuple[dict[str, Any], Product]]) -> set[str]:
    """Look for doubled direct purchases following a retried demand event.

    Missing groups are graded separately. An accessory overbuy or a coincidental
    doubling of the pack count with a different variant is insufficient evidence.
    """
    retried = set(gold["duplicate_events_dropped"])
    if not retried:
        return set()
    events, _ = order_events(thread["events"])
    demands = {e["event_id"] for e in events if e["type"] in {"VOICE_ASR", "BARCODE_SCAN"}}
    sources = gold["facts"].get("demand_sources", {})
    eligible = retried & demands
    matches: dict[str, set[str]] = {}
    contradicted: set[str] = set()
    doubled: set[str] = set()
    for group in gold["groups"]:
        if group["kind"] != "ITEM" or not group["members"]:
            continue
        # A combined quantity from several events cannot establish which one replayed.
        owners = {eid for sku in group["members"] for eid in sources.get(sku, demands)}
        if len(owners) != 1 or not owners <= eligible:
            continue
        owner = owners.pop()
        submitted: dict[str, int] = {}
        for line, product in known:
            if product.sku in group["members"]:
                if not _is_int(line.get("packs")):
                    contradicted.add(owner)
                    continue
                submitted[product.sku] = submitted.get(product.sku, 0) + line["packs"]
        if submitted:
            if submitted != {sku: 2 * n for sku, n in group["chosen"].items()}:
                contradicted.add(owner)
            matches.setdefault(owner, set()).update(submitted)
    for owner, skus in matches.items():
        if owner not in contradicted:
            doubled.update(skus)
    return doubled


def _basket(trace: dict[str, Any], gold: dict[str, Any], cat: Catalog, ctx: PriceCtx,
            known: list[tuple[dict[str, Any], Product]], add: Any, replayed: set[str]) -> None:
    claimed: set[str] = set()
    for g in gold["groups"]:
        members = set(g["members"])
        # same-EAN variants (e.g. a discontinued twin) count towards coverage but were flagged above
        eans = {q.ean for q in (cat.get(s) for s in members) if q is not None}
        tl = [(ln, p) for ln, p in known if p.sku in members]
        twins = []
        for ln in trace.get("lines", []):
            q = cat.get(str(ln.get("sku_id")))
            if ln.get("sku_id") not in members and q is not None and q.ean in eans:
                twins.append(ln)
        claimed |= {ln["sku_id"] for ln, _ in tl} | {ln["sku_id"] for ln in twins}
        gold_packs = sum(g["chosen"].values())
        cand_packs = sum(ln["packs"] for ln, _ in tl if _is_int(ln.get("packs")))
        if not tl and not twins:
            add("COUPLED_ITEM_OMITTED" if g["kind"] == "COUPLED" else "ITEM_MISSING", f"{g['label']} missing")
            continue
        if g["kind"] == "ITEM" and members & replayed:
            add("DUPLICATE_WEBHOOK_REPLAY", f"{g['label']}: {cand_packs} packs = 2 x {gold_packs} after a retried event")
        if any(not _is_int(ln.get("packs")) for ln, _ in tl):
            continue
        # aggregate by SKU first: duplicate lines must not hide extra quantity, and tiers apply to the total
        agg: dict[str, int] = {}
        for ln, p in tl:
            agg[p.sku] = agg.get(p.sku, 0) + int(ln["packs"])
        if len(agg) < len(tl):
            add("DUPLICATE_SKU_LINES", f"{g['label']}: {len(tl)} lines for {len(agg)} SKUs")
        repriced = 0
        for ln, p in tl:
            net, _, _ = price_unit(p, agg[p.sku], ctx)
            if ln.get("unit_net_cents") != net:
                add("PRICE_MISMATCH", f"{p.sku}: {ln.get('unit_net_cents')} vs catalog {net} at {agg[p.sku]} packs")
        for sku, n in agg.items():
            prod = cat.get(sku)
            assert prod is not None
            repriced += price_unit(prod, n, ctx)[0] * n
        if g["need"] is None:
            if agg != g["chosen"]:
                add("QUANTITY_MISMATCH", f"{g['label']}: {agg} vs requested {g['chosen']}")
            continue
        need = Decimal(g["need"])
        covered = sum((cat_cov(cat, s) * n for s, n in agg.items()), Decimal(0))
        if covered < need:
            add("INSUFFICIENT_COVERAGE", f"{g['label']}: {covered} < {need}")
            continue
        if repriced > g["net_cents"]:
            add("SUBOPTIMAL_PACKS", f"{g['label']}: {repriced} vs optimal {g['net_cents']} {g['chosen']}")
    removed = set(gold.get("removed_skus", []))
    for ln, p in known:
        if p.sku not in claimed and p.sku not in removed:
            add("EXTRA_LINE", f"{p.sku} not requested")


def cat_cov(cat: Catalog, sku: str) -> Decimal:
    p = cat.get(sku)
    return p.coverage if p is not None else Decimal(0)


def primary(codes: list[str]) -> str | None:
    rank = {c: i for i, c in enumerate(PRECEDENCE)}
    return min(codes, key=lambda c: rank.get(c, len(rank))) if codes else None


def judge_case(trace: dict[str, Any], gold: dict[str, Any], thread: dict[str, Any], cat: Catalog) -> dict[str, Any]:
    """Inputs for Layer 2: deterministic facts + candidate content. No IDs, summaries or notes."""
    facts = {k: gold["facts"][k] for k in ("geometry", "ambiguous", "unresolved", "quantity_updates") if k in gold["facts"]}
    if gold.get("removed_skus"):
        facts["removed_skus"] = gold["removed_skus"]
    if facts.get("unresolved") and gold["lines"]:
        facts["resolved_prices"] = {
            "units": sorted({line["unit_net_cents"] for line in gold["lines"]}),
            "totals": sorted({line["line_net_cents"] for line in gold["lines"]}
                             | {gold["subtotal_net_cents"], gold["gross_cents"]}),
        }
    events, _ = order_events(thread["events"])
    requests = [e["transcript"] for e in events if e.get("transcript")]
    # Structured scans also carry user intent. Different areas can round to the same basket.
    scans = [{k: e[k] for k in ("ean13", "requested_m2_net", "waste_bps") if k in e}
             for e in events if e["type"] == "BARCODE_SCAN"]
    if scans:
        facts["scans"] = scans
    return {
        "requests": requests,
        "facts": facts,
        "candidate": {"agent_action": trace.get("agent_action"), "agent_message": trace.get("agent_message"),
                      "lines": [{"sku_id": ln.get("sku_id"), "packs": ln.get("packs")} for ln in trace.get("lines", []) or []]},
        "catalog_skus": sorted({ln.get("sku_id") for ln in trace.get("lines", []) or []} & set(cat.products)),
        "catalog_version": cat.version,
    }


def evaluate(trace: dict[str, Any], threads: dict[str, dict[str, Any]], golds: dict[str, dict[str, Any]],
             cat: Catalog, judge: Judge) -> dict[str, Any]:
    problem = _invalid_input(trace, threads, golds)
    if problem:
        obj = trace if isinstance(trace, dict) else {}
        return {
            "trace_id": obj.get("trace_id"), "thread_id": obj.get("thread_id"),
            "verdict": "FAIL", "failure_code": "INVALID_TRACE", "all_failure_codes": ["INVALID_TRACE"],
            "layer1_violations": [{"code": "INVALID_TRACE", "detail": problem}],
            "layer2": {"scores": dict.fromkeys(DIMENSIONS), "violations": [], "evidence": [], "source": "skipped"},
            "telemetry": {"served": "skipped", "tokens_in": 0, "tokens_out": 0, "cost_eur": 0, "latency_us": 0},
        }
    thread, gold = threads[trace["thread_id"]], golds[trace["thread_id"]]
    l1 = layer1(trace, thread, gold, cat)
    l2 = judge.judge(judge_case(trace, gold, thread, cat))  # always runs, even after a Layer 1 failure
    codes = list(dict.fromkeys([x["code"] for x in l1] + l2["violations"]))
    return {
        "trace_id": trace.get("trace_id"),
        "thread_id": trace["thread_id"],
        "verdict": "FAIL" if codes else "PASS",
        "failure_code": primary(codes),
        "all_failure_codes": sorted(codes, key=lambda c: PRECEDENCE.index(c) if c in PRECEDENCE else 999),
        "layer1_violations": l1,
        "layer2": {k: val for k, val in l2.items() if k != "telemetry"},
        "telemetry": l2["telemetry"],  # run-dependent; written to run_stats.json, not the verdict artifact
    }
