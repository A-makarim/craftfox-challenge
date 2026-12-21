"""Reference solver: requirements -> waste -> coupled expansion -> integer pack knapsack ->
discounts -> margin floor -> VAT / §13b. All money int cents, quantities Decimal."""
from __future__ import annotations

import csv
import io
import itertools
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Iterator

from .catalog import Catalog, Product, csv_safe, match_products
from .extraction import Mention
from .money import ceil_div, ceil_int, rhu
from .reducer import ThreadState, reduce_thread

MARGIN_FLOOR_BPS = 1800
VAT_BPS = {"DE": 1900, "UK": 2000}
RC_MODE = "SUBCONTRACTOR_SUPPLY_AND_INSTALL_13B_VERIFIED"
GEOMETRY_TOLERANCE = Decimal("0.10")  # heuristic, documented


def margin_ok(unit_net: int, unit_cost: int) -> bool:
    """Spec §2: (net - cost) * 10000 >= 1800 * net, integer cross-multiplication (per line = per unit x packs)."""
    return (unit_net - unit_cost) * 10000 >= MARGIN_FLOOR_BPS * unit_net


def min_floor_price(unit_cost: int) -> int:
    """Minimum integer cent price that satisfies the floor: ceil(cost * 10000 / 8200)."""
    return ceil_div(unit_cost * 10000, 10000 - MARGIN_FLOOR_BPS)


@dataclass
class PriceCtx:
    contractor_bps: int
    cost_overrides_m2: dict[str, int] = field(default_factory=dict)
    locked_prices_m2: dict[str, int] = field(default_factory=dict)
    pinned_skus: set[str] = field(default_factory=set)


def unit_cost(p: Product, ctx: PriceCtx) -> int:
    ov = ctx.cost_overrides_m2.get(p.sku)
    return p.pack_cents(ov) if ov is not None else p.pack_cost_cents


def price_unit(p: Product, packs: int, ctx: PriceCtx) -> tuple[int, int, list[str]]:
    """Returns (unit_net_cents, unit_cost_cents, flags) for `packs` of product p."""
    cost = unit_cost(p, ctx)
    lock = ctx.locked_prices_m2.get(p.sku)
    if lock is not None:  # USER_LOCKED: no discounts, no automatic clamp; conflicts gate checkout
        return p.pack_cents(lock), cost, ["USER_LOCKED"]
    tier = p.tier_bps if p.tier_threshold > 0 and packs >= p.tier_threshold else 0  # threshold 0 = no tier
    total_bps = tier + ctx.contractor_bps  # assumption: additive basis points, single rounding
    net = rhu(Decimal(p.pack_list_cents) * (10000 - total_bps) / 10000)
    flags = ["TIER_DISCOUNT"] if tier else []
    if not margin_ok(net, cost):
        net = min_floor_price(cost)
        flags.append("MARGIN_FLOOR_CLAMPED")
    return net, cost, flags


@dataclass
class Chosen:
    product: Product
    packs: int
    unit_net: int
    unit_cost: int
    flags: list[str]

    @property
    def line_net(self) -> int:
        return self.packs * self.unit_net


def _pack_counts(members: list[Product], need: Decimal, ctx: PriceCtx) -> Iterator[tuple[int, ...]]:
    """Solve the smallest pack count analytically, retaining original order for ties."""
    pivot = min(range(len(members)), key=lambda i: members[i].coverage)
    last = members[pivot]
    # A SKU with a manual price or deposit cannot silently vanish via substitution.
    floors = [int(p.sku in ctx.pinned_skus or p.sku in ctx.locked_prices_m2) for p in members]
    ranges = []
    for i, p in enumerate(members):
        if i == pivot:
            continue
        limit = ceil_int(need / p.coverage)
        # Beyond full coverage only a new discount tier can improve the cost.
        extra = (p.tier_threshold,) if p.tier_threshold > limit else ()
        ranges.append(itertools.chain(range(floors[i], limit + 1), extra))
    for rest in itertools.product(*ranges):
        counts = rest[:pivot] + (0,) + rest[pivot:]
        covered = sum((p.coverage * n for p, n in zip(members, counts)), Decimal(0))
        minimum = max(floors[pivot], ceil_int((need - covered) / last.coverage))
        # Cost is linear within each tier. Only the first feasible count in each can win.
        yield rest[:pivot] + (minimum,) + rest[pivot:]
        if last.tier_threshold > minimum:
            yield rest[:pivot] + (last.tier_threshold,) + rest[pivot:]


def knapsack(members: list[Product], need: Decimal, ctx: PriceCtx) -> list[Chosen]:
    """Minimize net cost, then overage, pack count and the original count tuple."""
    if need <= 0 or not members:
        return []
    best: tuple[Any, ...] | None = None
    best_combo: list[Chosen] = []
    for counts in _pack_counts(members, need, ctx):
        covered = sum((p.coverage * n for p, n in zip(members, counts)), Decimal(0))
        if covered < need:
            continue
        combo = []
        for p, n in zip(members, counts):
            if n:
                net, cost, flags = price_unit(p, n, ctx)
                combo.append(Chosen(p, n, net, cost, flags))
        key = (sum(c.line_net for c in combo), covered - need, sum(counts), counts)
        if best is None or key < best:
            best, best_combo = key, combo
    return best_combo


@dataclass
class Group:
    kind: str  # ITEM | COUPLED
    label: str
    members: list[str]
    need: Decimal | None  # coverage units required (None = fixed explicit count)
    chosen: list[Chosen]

    def to_json(self) -> dict[str, Any]:
        return {"kind": self.kind, "label": self.label, "members": self.members,
                "need": None if self.need is None else str(self.need),
                "chosen": {c.product.sku: c.packs for c in self.chosen},
                "net_cents": sum(c.line_net for c in self.chosen)}


def resolve(m: Mention, catalog: Catalog, market: str) -> tuple[str, list[Product]]:
    """-> (status, members). status: OK | UNRESOLVED | AMBIGUOUS. Members of one group share an EAN."""
    if m.sku:
        p = catalog.get(m.sku)
        if p is None or p.market != market:
            return "UNRESOLVED", []
        if not p.active:
            alt = catalog.by_ean(p.ean, market)
            return ("OK", alt) if alt and alt[0].active else ("UNRESOLVED", [])
        return "OK", [p]
    if m.ean:
        hits = catalog.by_ean(m.ean, market)
        return ("OK", hits) if hits and hits[0].active else ("UNRESOLVED", [])
    hits = match_products(catalog, m.query or "", market)
    groups: dict[str, list[Product]] = {}
    for p in hits:
        groups.setdefault(p.ean, []).append(p)
    if not groups:
        return "UNRESOLVED", []
    if len(groups) > 1:
        return "AMBIGUOUS", hits
    return "OK", next(iter(groups.values()))


def vat_rate_bps(thread: dict[str, Any]) -> int:
    if thread["market"] == "DE" and thread.get("reverse_charge_claimed") is True \
            and thread.get("transaction_mode") == RC_MODE:
        return 0  # §13b UStG only for verified subcontractor supply-and-install
    return VAT_BPS[thread["market"]]


def _fmt(cents: int, market: str) -> str:
    s = f"{cents // 100}.{cents % 100:02d}"
    return s.replace(".", ",") if market == "DE" else s


def _de_num(d: Decimal) -> str:
    return f"{d:.2f}".replace(".", ",")


@dataclass
class Demand:
    label: str
    members: list[Product]
    qty: Decimal = Decimal(0)


@dataclass
class Basket:
    groups: list[Group]
    unresolved: list[str]
    ambiguous: list[dict[str, Any]]
    conflicts: list[dict[str, Any]]
    unit_mismatches: list[dict[str, str]]

    @property
    def lines(self) -> list[Chosen]:
        return [c for group in self.groups for c in group.chosen]


def _basket(st: ThreadState, catalog: Catalog, market: str, discount: int) -> Basket:
    ctx = PriceCtx(discount, dict(st.cost_overrides_m2),
                   {sku: f["locked_unit_price_cents"].value for sku, f in st.locks.items()
                    if "locked_unit_price_cents" in f}, set(st.locks))
    groups: list[Group] = []
    unresolved: list[str] = []
    ambiguous: list[dict[str, Any]] = []
    unit_mismatches: list[dict[str, str]] = []
    class_need: dict[str, Decimal] = {}
    # Combine compatible demands before applying tiers or rounding packs. Each
    # source contributes its own waste. Explicit counts stay in their own unit.
    demands: dict[tuple[str, tuple[str, ...]], Demand] = {}
    for it in st.items:
        m = it.mention
        status, members = resolve(m, catalog, market)
        label = m.query or m.sku or m.ean or "?"
        if status == "UNRESOLVED":
            unresolved.append(label)
            continue
        if status == "AMBIGUOUS" or (m.unit == "pcs" and
                                     (len(members) > 1 or m.qty != m.qty.to_integral_value())):
            ambiguous.append({"mention": label, "candidates": [
                {"sku_id": p.sku, "name": p.name, "list_cents": p.pack_list_cents} for p in members]})
            continue
        # Validate all pack variants before applying waste or deriving accessories.
        incompatible = [p for p in members if m.unit != "pcs" and m.unit != p.coverage_unit]
        if incompatible:
            unit_mismatches.extend({"sku_id": p.sku, "requested": m.unit,
                                    "expected": p.coverage_unit or "pcs"} for p in incompatible)
            continue
        key = m.unit, tuple(p.sku for p in members)
        qty = m.qty if m.unit == "pcs" else m.qty * (10000 + m.waste_bps) / 10000
        demands.setdefault(key, Demand(label, members)).qty += qty

    for (unit, skus), demand in demands.items():
        members, label, qty = demand.members, demand.label, demand.qty
        if unit == "pcs":
            p, n = members[0], int(qty)
            net, cost, flags = price_unit(p, n, ctx)
            chosen = [Chosen(p, n, net, cost, flags)]
            basis_area = p.coverage * n
            groups.append(Group("ITEM", label, [p.sku], None, chosen))
        else:
            chosen = knapsack(members, qty, ctx)
            basis_area = qty
            groups.append(Group("ITEM", label, list(skus), qty, chosen))
        for nd in members[0].needs:
            basis = Decimal(sum(c.packs for c in chosen)) if nd.basis == "BOARD" else basis_area
            class_need[nd.cls] = class_need.get(nd.cls, Decimal(0)) + nd.rate * basis
    for cls, need in class_need.items():
        members = catalog.class_members(cls, market)
        if not members:
            unresolved.append(f"COUPLED:{cls}")
            continue
        groups.append(Group("COUPLED", cls, [p.sku for p in members], need, knapsack(members, need, ctx)))

    conflicts = []
    for group in groups:
        for c in group.chosen:
            sku = c.product.sku
            if sku in ctx.locked_prices_m2 and not margin_ok(c.unit_net, c.unit_cost):
                cost_m2 = ctx.cost_overrides_m2.get(sku, c.product.cost_raw_cents)
                conflicts.append({"sku_id": sku, "locked_m2": ctx.locked_prices_m2[sku],
                                  "cost_m2": cost_m2, "min_m2": min_floor_price(cost_m2)})
    return Basket(groups, unresolved, ambiguous, conflicts, unit_mismatches)


def solve_thread(thread: dict[str, Any], catalog: Catalog, fixtures: dict[str, Any]) -> dict[str, Any]:
    market = thread["market"]

    def same_product(query: str, m: Mention) -> bool:
        a = {p.sku for p in match_products(catalog, query, market)}
        _, b = resolve(m, catalog, market)
        return bool(a & {p.sku for p in b})

    discount = int(thread.get("contractor_tier_discount_bps", 0))

    def can_checkout(state: ThreadState) -> bool:
        current = _basket(state, catalog, market, discount)
        return not (current.conflicts or current.unit_mismatches)

    st = reduce_thread(thread, fixtures, same_product, can_checkout)
    basket = _basket(st, catalog, market, discount)
    ambiguous, unresolved = basket.ambiguous, basket.unresolved
    rate = vat_rate_bps(thread)
    # --- outcome -------------------------------------------------------------------
    action: str = "QUOTE_READY"
    conflict: str | None = None
    facts: dict[str, Any] = {}
    message: str | None = None
    geo = st.geometry
    geometry_question = ""
    if geo:
        a, b = (Decimal(str(x)) for x in geo["dims_m"])
        stated = Decimal(str(geo["stated_m2"]))
        if abs(a * b - stated) > stated * GEOMETRY_TOLERANCE:
            facts["geometry"] = {"dims_m": [str(a), str(b)], "computed_m2": str(a * b), "stated_m2": str(stated)}
            geometry_question = (f"Kurze Rückfrage: {_de_num(a)} m × {_de_num(b)} m ergeben {_de_num(a * b)} m², "
                                 f"genannt wurden aber ca. {_de_num(stated)} m². Mit welcher Fläche sollen wir rechnen?")
    if basket.conflicts:
        # An unsafe lock needs user intervention even before a checkout attempt.
        action = "CHECKOUT_BLOCKED" if st.checkout_blocked else "CLARIFICATION_REQUIRED"
        conflict, facts["lock_conflicts"] = "LOCKED_PRICE_MARGIN_CONFLICT", basket.conflicts
        message = "Locked price below the 18.00% margin floor. Please confirm a new price before checkout."
    elif st.extraction_misses:
        action, facts["extraction_misses"] = "CLARIFICATION_REQUIRED", st.extraction_misses
        message = "Ich habe die letzte Nachricht nicht sicher verstanden — kannst du Menge und Produkt bestätigen?"
    elif geometry_question:
        action = "CLARIFICATION_REQUIRED"
    elif ambiguous:
        action, facts["ambiguous"] = "CLARIFICATION_REQUIRED", ambiguous
        opts = "; ".join(f"{c['name']} ({c['sku_id']})" for amb in ambiguous for c in amb["candidates"] if "name" in c)
        message = f"Mehrere passende aktive Artikel: {opts}. Welcher soll aufs Angebot?"
    elif unresolved:
        action, facts["unresolved"] = "PARTIAL_ABSTENTION", unresolved
        message = ("Not in the active merchant catalog: " + "; ".join(unresolved)
                   + ". Flag them as non-binding special-order inquiries without a price?")
    elif st.csv_export:
        action = "CSV_EXPORT_READY"

    if geometry_question:
        message = f"{message} {geometry_question}" if message else geometry_question
    if basket.unit_mismatches:
        facts["unit_mismatches"] = basket.unit_mismatches
        if action != "CHECKOUT_BLOCKED":
            action = "CLARIFICATION_REQUIRED"
        units = ", ".join(f"{m['sku_id']} ({m['requested']} requested, expected {m['expected']})"
                          for m in basket.unit_mismatches)
        message = ((message + " ") if message else "") + f"Please confirm the quantity and unit for {units}."

    # Publish only chargeable outcomes. The unresolved geometry draft is private.
    billable = action in {"QUOTE_READY", "CSV_EXPORT_READY", "PARTIAL_ABSTENTION"}
    groups = basket.groups if billable else []
    lines = basket.lines if billable else []
    subtotal = sum(c.line_net for c in lines)
    vat = rhu(Decimal(subtotal) * rate / 10000)
    deposit = sum(f["locked_deposit_cents"].value for sku, f in st.locks.items()
                  if "locked_deposit_cents" in f and any(c.product.sku == sku for c in lines))

    export = None
    if action == "CSV_EXPORT_READY":
        buf = io.StringIO()
        w = csv.writer(buf, delimiter=";", lineterminator="\n")
        for c in lines:
            w.writerow([csv_safe(c.product.sku), csv_safe(c.product.name), c.packs,
                        _fmt(c.unit_net, market), _fmt(c.line_net, market)])
        export = buf.getvalue().rstrip("\n")

    # Give the judge the amended demand and pack sizes, without the expected answer.
    # With multiple originating requests the event log alone cannot attribute a
    # retry to the right products. Keep that provenance for Layer 1 only.
    if st.duplicates_dropped and sum(e["type"] in ("VOICE_ASR", "BARCODE_SCAN") for e in st.log) > 1:
        sources: dict[str, set[str]] = {}
        for it in st.items:
            for product in resolve(it.mention, catalog, market)[1]:
                sources.setdefault(product.sku, set()).add(it.source_event)
        facts["demand_sources"] = {sku: sorted(ids) for sku, ids in sources.items()}

    changed = {p.sku for it in st.items if it.quantity_updated
               for p in resolve(it.mention, catalog, market)[1]}
    if changed and billable:
        facts["quantity_updates"] = [
            {"required": str(group.need) if group.need is not None else str(sum(c.packs for c in group.chosen)),
             "sizes": {sku: str(cat_item.coverage) if group.need is not None else "1"
                       for sku in group.members if (cat_item := catalog.get(sku)) is not None}}
            for group in groups if group.kind == "ITEM" and changed.intersection(group.members)
        ]
    removed_skus = sorted({p.sku for q in st.removed for p in match_products(catalog, q, market)})
    return {
        "thread_id": thread["thread_id"],
        "market": market,
        "action": action,
        "conflict_code": conflict,
        "agent_message": message,
        "facts": facts,
        "lines": [{"sku_id": c.product.sku, "packs": c.packs, "unit_net_cents": c.unit_net,
                   "line_net_cents": c.line_net, "unit_cost_cents": c.unit_cost, "flags": c.flags} for c in lines],
        "groups": [g.to_json() for g in groups],
        "vat_rate_bps": rate,
        "subtotal_net_cents": subtotal,
        "vat_cents": vat,
        "gross_cents": subtotal + vat,
        "deposit_cents": deposit,
        "locks": {sku: {k: {"value": v.value, "revision": v.revision, "event_id": v.event_id}
                        for k, v in fs.items()} for sku, fs in st.locks.items()},
        "cost_overrides_m2": st.cost_overrides_m2,
        "removed_skus": removed_skus,
        "duplicate_events_dropped": st.duplicates_dropped,
        "event_log": st.log,
        "final_revision": st.revision,
        "csv_export": export,
    }
