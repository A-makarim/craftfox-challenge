"""Offline regression benchmark: grade N distinct candidate traces end to end with a cold judge cache.

Candidates = the 18 supplied traces + the 15 mutants, each with k deterministic quantity
perturbations (k = 0..17) -> 594 distinct candidates (distinct content, distinct cache keys).
They are derived from the supplied fixtures, so this measures replay throughput, not new coverage.
"""
from __future__ import annotations

import copy
import json
import sys
import time
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from craftfox import mutations as mut  # noqa: E402
from craftfox.catalog import load_catalog  # noqa: E402
from craftfox.evaluator import evaluate  # noqa: E402
from craftfox.extraction import load_fixtures  # noqa: E402
from craftfox.judge import Judge  # noqa: E402
from craftfox.solver import solve_thread  # noqa: E402


def main() -> None:
    load = lambda n: json.loads((ROOT / "data" / n).read_text(encoding="utf-8"), parse_float=Decimal)  # noqa: E731
    cat = load_catalog(ROOT / "data/merchant_catalog_hostile.csv")
    fx = load_fixtures(ROOT / "data/extraction_fixtures.json")
    threads = {t["thread_id"]: t for t in load("whatsapp_event_streams.json")}
    t_solve = time.perf_counter()
    golds = {k: solve_thread(t, cat, fx) for k, t in threads.items()}
    t_solve = time.perf_counter() - t_solve

    seeds = list(load("evaluation_traces_18.json"))
    for i, m in enumerate(mut.MUTATIONS):
        seeds.append(m.inject(mut.project(golds[m.baseline], f"M{i}"), golds[m.baseline]))
    cands = []
    for s in seeds:
        for k in range(18):
            c = copy.deepcopy(s)
            c["trace_id"] = f"{s['trace_id']}-{k}"
            if k and c.get("lines") and isinstance(c["lines"][0].get("packs"), int) and "vat_rate_bps" in c:
                c["lines"][0]["packs"] += k
                mut.retotal(c)
            elif k:
                c["agent_message"] = (c.get("agent_message") or "") + " " * k
            cands.append(c)
    judge = Judge()
    t0 = time.perf_counter()
    fails = sum(evaluate(c, threads, golds, cat, judge)["verdict"] == "FAIL" for c in cands)
    dt = time.perf_counter() - t0
    print(f"{len(cands)} distinct candidates graded in {dt:.2f}s "
          f"({dt / len(cands) * 1000:.2f} ms each, solve {t_solve * 1000:.1f} ms for 12 threads); "
          f"{fails} FAIL; judge paths {judge.stats}")


if __name__ == "__main__":
    main()
