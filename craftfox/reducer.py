"""Causal multi-turn event reducer with idempotency, ordering and field-level lock provenance."""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Callable

from .extraction import Intent, Mention, extract


@dataclass
class Item:
    mention: Mention
    source_event: str
    quantity_updated: bool = False


@dataclass
class LockField:
    value: int
    revision: int  # revision produced by the lock edit
    event_id: str


@dataclass
class ThreadState:
    items: list[Item] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)  # removal queries that were applied
    locks: dict[str, dict[str, LockField]] = field(default_factory=dict)  # sku -> field -> lock
    cost_overrides_m2: dict[str, int] = field(default_factory=dict)  # thread-local, never global
    geometry: dict[str, Any] | None = None
    csv_export: bool = False
    checkout_blocked: bool = False
    extraction_misses: list[str] = field(default_factory=list)
    revision: int = 0
    log: list[dict[str, Any]] = field(default_factory=list)
    duplicates_dropped: list[str] = field(default_factory=list)

    def lock_revision(self) -> int:
        return max((f.revision for fs in self.locks.values() for f in fs.values()), default=0)


def order_events(events: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    """Idempotency first (keep the first delivery of each event_id), then causal order by seq_ts."""
    seen: set[str] = set()
    unique, dups = [], []
    for ev in events:
        if ev["event_id"] in seen:
            dups.append(ev["event_id"])
            continue
        seen.add(ev["event_id"])
        unique.append(ev)
    return sorted(unique, key=lambda e: (e["seq_ts"], e["event_id"])), dups


def reduce_thread(thread: dict[str, Any], fixtures: dict[str, Any],
                  resolve_same_product: Callable[[str, Mention], bool],
                  checkout_gate: Callable[[ThreadState], bool]) -> ThreadState:
    """resolve_same_product(query_a, query_b_or_mention) -> bool is injected by the solver (catalog-aware)."""
    st = ThreadState()
    events, st.duplicates_dropped = order_events(thread["events"])
    for ev in events:
        eid, etype = ev["event_id"], ev["type"]
        decision = "APPLIED"
        checkout: dict[str, str] = {}
        if etype == "STALE_AGENT_PATCH":
            if int(ev["base_revision"]) < st.lock_revision():
                decision = "REJECTED_STALE_PATCH"  # predates a craftsman UI lock: never overwrite
            else:
                decision = "APPLIED_NOOP"  # no structured changes carried by the patch
        elif etype == "CRAFTSMAN_UI_LOCK_EDIT":
            locks = ev["locks"]
            sku = locks["sku_id"]
            new_rev = st.revision + 1
            for k, v in locks.items():
                if k != "sku_id":
                    st.locks.setdefault(sku, {})[k] = LockField(int(v), new_rev, eid)
        elif etype == "CATALOG_COST_HIKE":
            st.cost_overrides_m2[ev["sku_id"]] = int(ev["new_wholesale_cost_per_m2_cents"])
        elif etype == "ORDER_CHECKOUT_ATTEMPT":
            # Snapshot the attempt here so a later price change cannot rewrite it.
            st.checkout_blocked = not checkout_gate(st)
            checkout["checkout"] = "CHECKOUT_BLOCKED" if st.checkout_blocked else "CHECKOUT_ALLOWED"
        else:
            intent: Intent = extract(ev, fixtures)
            if intent.cache == "MISS":
                st.extraction_misses.append(eid)
                decision = "EXTRACTION_MISS"
            for m in intent.mentions:
                if m.qty.is_finite() and m.qty > 0:
                    st.items.append(Item(m, eid))
                else:
                    st.extraction_misses.append(eid)
                    decision = "INVALID_QUANTITY"
            for q in intent.removals:
                before = len(st.items)
                st.items = [it for it in st.items if not resolve_same_product(q, it.mention)]
                if len(st.items) < before:
                    st.removed.append(q)
            for upd in intent.updates:
                targets = [it for it in st.items if (upd.query is None and it.mention.unit == upd.unit)
                           or (upd.query is not None and resolve_same_product(upd.query, it.mention))]
                if len(targets) == 1 and upd.qty.is_finite() and upd.qty > 0:
                    t = targets[0]
                    t.quantity_updated = True
                    t.mention = Mention(t.mention.query, t.mention.sku, t.mention.ean, Decimal(upd.qty),
                                        upd.unit, t.mention.waste_bps)
                else:
                    st.extraction_misses.append(eid)  # ambiguous update target -> clarify
            if intent.geometry:
                st.geometry = intent.geometry
            st.csv_export = st.csv_export or intent.csv_export
        if decision.startswith("APPLIED") or decision == "EXTRACTION_MISS":
            st.revision += 1
        st.log.append({"event_id": eid, "type": etype, "decision": decision, "revision_after": st.revision, **checkout})
    return st
