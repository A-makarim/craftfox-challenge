"""CraftFox reference solver + two-layer pre-deploy verifier + mutation harness.

    python run_eval.py                       # solve threads, grade traces, run mutation self-test
    python run_eval.py --self-test-mutations # mutation harness only; exit 1 if any mutant survives
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from decimal import Decimal
from pathlib import Path
from typing import Any

from craftfox.catalog import load_catalog
from craftfox.evaluator import evaluate
from craftfox.extraction import load_fixtures
from craftfox.judge import Judge
from craftfox.mutations import report_md, run_self_test
from craftfox.solver import solve_thread

ROOT = Path(__file__).resolve().parent
DATA, ART = ROOT / "data", ROOT / "artifacts"


def _load(name: str) -> Any:
    return json.loads((DATA / name).read_text(encoding="utf-8"), parse_float=Decimal)


def _dump(path: Path, obj: Any) -> None:
    # newline="\n": byte-identical artifacts on every OS (Windows would otherwise write CRLF)
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8", newline="\n")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--self-test-mutations", action="store_true", help="run only the 15-fault mutation harness")
    ap.add_argument("--no-cache", action="store_true", help="ignore the Layer 2 replay cache")
    args = ap.parse_args(argv)

    t0 = time.perf_counter_ns()
    ART.mkdir(exist_ok=True)
    cat = load_catalog(DATA / "merchant_catalog_hostile.csv")
    fixtures = load_fixtures(DATA / "extraction_fixtures.json")
    threads = {t["thread_id"]: t for t in _load("whatsapp_event_streams.json")}
    cache_path = ART / "judge_cache.json"
    cache: dict[str, Any] = {}
    if not args.no_cache and cache_path.is_file():
        try:
            loaded = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cache = loaded
        except (ValueError, OSError):
            print("Ignoring unreadable judge cache.", file=sys.stderr)
    judge = Judge.from_env(cache)
    golds = {tid: solve_thread(t, cat, fixtures) for tid, t in threads.items()}
    trace_calls: list[dict[str, Any]] = []

    if not args.self_test_mutations:
        _dump(ART / "solved_threads.json", {
            "catalog_version": cat.version, "quarantined": cat.quarantined, "threads": list(golds.values())})
        verdicts = [evaluate(tr, threads, golds, cat, judge) for tr in _load("evaluation_traces_18.json")]
        trace_calls = [{"trace_id": v["trace_id"], **v.pop("telemetry")} for v in verdicts]
        _dump(ART / "trace_verdicts.json", {"catalog_version": cat.version, "verdicts": verdicts})
        n_pass = sum(v["verdict"] == "PASS" for v in verdicts)
        print(f"solved {len(golds)} threads; graded {len(verdicts)} traces: {n_pass} PASS / {len(verdicts) - n_pass} FAIL")
        for v in verdicts:
            print(f"  {v['trace_id']}  {v['verdict']:4}  {v['failure_code'] or ''}")

    mutation_start = len(judge.calls)
    ok, rows = run_self_test(threads, golds, cat, judge)
    (ART / "mutation_report.md").write_text(report_md(ok, rows), encoding="utf-8", newline="\n")
    killed = sum(r["result"] == "KILLED" for r in rows)
    print(f"mutation self-test: {killed}/{len(rows)} killed -> {'PASS' if ok else 'FAIL'}")
    for r in rows:
        if r["result"] != "KILLED":
            print(f"  SURVIVOR {r['fault']}: {r['result']} observed={r['observed']}")

    _dump(cache_path, judge.cache)
    # written last so the totals cover the whole invocation (traces + mutation harness)
    _dump(ART / "run_stats.json", {"mode": "self-test-mutations" if args.self_test_mutations else "full",
                                   "trace_calls": trace_calls, "mutation_calls": judge.calls[mutation_start:],
                                   "judge_totals": judge.stats})
    s = judge.stats
    print(f"layer2: replay={s['replay']} fallback={s['fallback']} live={s['live']} "
          f"tokens={s['tokens_in']}/{s['tokens_out']} cost=EUR {s['cost_eur']:.4f}")
    print(f"total runtime {(time.perf_counter_ns() - t0) // 1_000_000} ms")
    if not ok:  # explicit exit, not assert, so `python -O` cannot strip the gate
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
