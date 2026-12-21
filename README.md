# CraftFox reference solver and pre-deploy verifier

Solution to the CraftFox 2-hour AI engineering challenge ([CHALLENGE.md](CHALLENGE.md)).
Design notes and the decisions taken where the brief leaves room: [ARCHITECTURE.md](ARCHITECTURE.md).

## Run

Python 3.10+, standard library only.

```
python run_eval.py                         # solve, grade, mutation self-test; writes artifacts/
python run_eval.py --self-test-mutations   # exit 1 if any of the 15 mutants survives
python -m pip install pytest && python -m pytest -q
python scripts/bench.py                    # offline throughput over 594 distinct candidates
```

Optional live judge: `CRAFTFOX_LIVE_LLM=1 ANTHROPIC_API_KEY=... python run_eval.py --no-cache`.

## CI

Every PR runs `run_eval.py`, the mutation gate, `pytest`, `mypy --strict`, the benchmark, and fails if committed
artifacts differ from a fresh run (Python 3.10 and 3.13).

## Output

| File | Content |
|---|---|
| `artifacts/solved_threads.json` | Reference solution for all 12 threads: action, lines in integer cents, VAT, locks, event decisions |
| `artifacts/trace_verdicts.json` | 18 verdicts: `verdict`, primary `failure_code`, all codes, Layer 1 violations, Layer 2 scores |
| `artifacts/mutation_report.md` | 15 injected faults, expected vs observed code and layer |

## Layout

```
craftfox/money.py       exact DE/UK number parsing, half-up rounding
craftfox/catalog.py     ingestion, sanitisation, quarantine, EAN resolution, product matching
craftfox/extraction.py  event -> intent (transcript-hash-bound fixtures offline)
craftfox/reducer.py     idempotent, causally ordered event reducer with field-level locks
craftfox/solver.py      knapsack, discounts, margin floor, VAT / §13b, outcomes
craftfox/judge.py       Layer 2 structured judge: replay, live, deterministic fallback
craftfox/evaluator.py   Layer 1 invariants + Layer 2, failure precedence
craftfox/mutations.py   15-fault mutation harness
scripts/                fixture authoring, benchmark
tests/                  pytest suite
```
