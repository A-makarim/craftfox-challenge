"""Cold, offline regression over distinct barcode requests and paired candidate responses."""
from __future__ import annotations

import sys
import time
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterator

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from craftfox.catalog import Catalog, load_catalog
from craftfox.evaluator import evaluate
from craftfox.judge import Judge
from craftfox.mutations import project, retotal
from craftfox.solver import solve_thread


def scenarios(cat: Catalog) -> Iterator[dict[str, Any]]:
    # One scenario per market, live EAN and net area. Boxes and pallets share an EAN.
    products = sorted({(p.market, p.ean) for p in cat.products.values() if p.active and p.needs})
    for market, ean in products:
        for area in range(1, 91):
            yield {
                "thread_id": f"{market}-{ean}-{area}", "market": market,
                "contractor_tier_discount_bps": (0, 500, 1000, 1600)[area % 4],
                "reverse_charge_claimed": False, "transaction_mode": "MERCHANT_DELIVERY_MATERIAL_ONLY",
                "events": [{"type": "BARCODE_SCAN", "event_id": "scan", "seq_ts": 1,
                            "base_revision": 0, "ean13": ean, "requested_m2_net": Decimal(area),
                            "waste_bps": 1000}],
            }


def check_pair(thread: dict[str, Any], cat: Catalog, judge: Judge) -> None:
    tid = thread["thread_id"]
    gold = solve_thread(thread, cat, {})
    trace = project(gold, "complete")
    result = evaluate(trace, {tid: thread}, {tid: gold}, cat, judge)
    if gold["action"] != "QUOTE_READY" or result["verdict"] != "PASS":
        raise ValueError(f"{tid}: invalid baseline {result['all_failure_codes']}")

    # Drop every pack of one required class and keep the monetary identities valid.
    coupled = next(group for group in gold["groups"] if group["kind"] == "COUPLED")
    trace["trace_id"] = "missing"
    trace["lines"] = [line for line in trace["lines"] if line["sku_id"] not in coupled["members"]]
    bad = evaluate(retotal(trace), {tid: thread}, {tid: gold}, cat, judge)
    if bad["failure_code"] != "COUPLED_ITEM_OMITTED":
        raise ValueError(f"{tid}: omission produced {bad['all_failure_codes']}")


def main() -> int:
    start = time.monotonic_ns()
    cat = load_catalog(ROOT / "data/merchant_catalog_hostile.csv")
    judge = Judge()
    count = 0
    for thread in scenarios(cat):
        check_pair(thread, cat, judge)
        count += 1
    ms = (time.monotonic_ns() - start) // 1_000_000
    unique = len(judge.cache)  # keys exclude event, trace and thread IDs
    print(f"{count} scenarios | {unique} distinct judgments | {count} PASS / {count} expected FAIL | "
          f"{ms} ms | live calls {judge.stats['attempts']} | EUR {judge.stats['cost_eur']}")
    return int(count < 500 or unique != 2 * count or ms >= 120_000 or judge.stats["attempts"] != 0)


if __name__ == "__main__":
    sys.exit(main())
