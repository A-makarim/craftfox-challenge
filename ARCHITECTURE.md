# Architecture

`python run_eval.py` solves 12 threads, grades 18 traces and runs the 15-fault mutation self-test in **0.06 s**
(stdlib only, offline). `python run_eval.py --self-test-mutations` exits 1 if any mutant survives. `python -m pytest -q`: 51 tests. CI runs all of it plus `mypy --strict` and an artifact-drift check on Python 3.10 and 3.13.

```
catalog.py   hostile CSV -> int cents (DE/UK locale), mojibake repair, quarantine (unit, price), ACTIVE>DISCONTINUED per EAN
extraction   event -> intent. Offline: fixtures bound to sha256(transcript); changed text = MISS -> clarification
reducer.py   dedup event_id -> order by seq_ts -> revisions, field-level locks, stale-patch rejection, deltas
solver.py    waste -> lock-aware integer knapsack -> tier + contractor discount -> 18% floor clamp -> VAT/§13b
evaluator    Layer 1 deterministic invariants + Layer 2 structured judge (replay | live | fallback)
mutations    golden solution -> public trace -> 15 injected faults -> must fail with the intended code and layer
```

**Exactness.** Money is integer cents, quantities `Decimal` (JSON parsed with `parse_float=Decimal`), half-up at each step,
integer cross-multiplication for the margin floor, integer ceiling division for the clamp. No floats, no `round()`.

**Layer 1 never trusts the candidate.** It recomputes line, subtotal, VAT-at-stated-rate and gross as separate identities,
then tax entitlement, catalog liveness, field-level locks, margin floor, CSV cells, and coverage/optimality per material
group by repricing the candidate's own counts. Trace IDs, summaries and notes are never inputs (renaming every ID and
stripping summaries gives identical verdicts; swapping two clarification messages fails both).

**Layer 2** gets deterministic facts (geometry numbers, ambiguous candidates, unresolved items, removed SKUs) plus the
candidate's action, message and lines, and returns one strict schema (4 scores 0–100, violation codes, evidence) on every
path. It always runs; it can fail a trace but cannot override a Layer 1 violation.

## 500+ scenarios in < 2 minutes and < €3 without flakiness
- **Deterministic first.** Arithmetic, tax, locks, catalog and optimality are code, so they cost nothing and never flake.
  Only semantic dimensions are judged.
- **Content-addressed replay.** Judge key = sha256(facts + candidate + rubric + schema + model + catalog version).
  CI replays identical inputs; only changed candidates miss. Replays are bit-identical, so no flakiness in CI.
- **Measured offline:** `scripts/bench.py` grades 594 distinct candidates (18 traces + 15 mutants × 18 perturbations,
  derived from the supplied fixtures) in 0.06 s, 0.11 ms each, cold cache.
- **Live budget (projected, not measured; no API key on the build machine):** ~1.2k input + 0.15k output tokens per
  judged case ≈ €0.006 at €3/€15 per MTok. 500 all-miss cases ≈ €3.0 worst case; typical PR diffs touch < 10 % of
  cases ≈ €0.30. Misses run in parallel with a 20 s timeout; malformed or late output falls back to the deterministic
  rubric, and the path, latency, tokens and cost of every call are recorded.

## Decisions where the brief leaves room
- Tier and contractor discounts add in basis points and are rounded once; tier needs `threshold > 0` and `packs >= threshold`.
- Tile `PK`/`KTN` list **and** wholesale prices are per m²; `PA` pallets and `TILES/PCE` skirting are per pack/piece.
- Coupled consumption uses `required_qty_with_waste` (TH-10: 44.275 kg → 2×20 kg + 1×5 kg), boards by count, summed per class.
- Knapsack bound per SKU: `max(ceil(need/coverage), tier_threshold)` — overbuying can be cheaper.
- Locks are per m² for tiles, applied **inside** the optimisation (TH-03: 23 cartons locked; 24 would win unlocked).
  Locked lines get no discounts or clamp; a lock below the floor blocks checkout. Deposit is reported outside VAT.
- §13b zero rate only for DE with `reverse_charge_claimed` **and** the verified subcontractor mode.
- Cost hikes are thread-local (TH-04 and TH-03 share an SKU). EAN checksums are invalid on 96 % of rows, so not a filter.
- Geometry: dimensions vs stated area more than 10 % apart → ask which surface (heuristic, explicit).
- Failure precedence: causal fault before downstream symptoms; all violations are kept.

## Limits
Extraction and Layer 2 run offline from fixtures and a deterministic rubric; the live LLM path is implemented and tested
with a fake transport only. The supplied passing traces exercise few positive-discount and clamp cases, so those are
covered by synthetic tests (pallet disabled → 37 boxes clamped to 4303).
