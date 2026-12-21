# CraftFox — 2-Hour Frontier AI Engineering Challenge

**Time Limit:** 120 minutes from kickoff  
**Allowed Tools:** Unrestricted use of frontier AI models & agentic coding tools (Claude Opus / Claude Code / Cursor / Gemini / etc.) is **expected and required**. This challenge is deliberately engineered so that manual coding or single-prompt copy-pasting will fail — solving all 5 coupled subsystems cleanly within 2 hours requires elite AI orchestration, decomposition, and systems rigor.  
**Language / Stack:** TypeScript (Node 20+) or Python (3.10+), strict typing, reproducible via a single CLI command.

---

## Context

CraftFox's WhatsApp AI Agent converts noisy craftsman voice notes, site photos, and barcode scans into structured quotes and builders' merchant material orders across **Germany (DE)** and the **United Kingdom (UK)**.

In January 2027, 22 builders' merchant branches go live. A single fractional tile box, wiped manual craftsman price override, CSV formula injection, wrong §13b reverse-charge VAT, or silently guessed ambiguous SKU breaks merchant trust immediately.

Your task is to build the **CraftFox Reference Solver + Two-Layer Pre-Deploy Verification & Mutation-Testing Engine** against the provided hostile dataset in `./data/`:
- `data/merchant_catalog_hostile.csv` (105 DE/UK SKUs with real ERP defects)
- `data/whatsapp_event_streams.json` (12 multi-turn event-sourced threads)
- `data/evaluation_traces_18.json` (18 candidate agent traces to classify as `PASS` or `FAIL` with exact root-cause invariant codes)

---

## The 5 Required Subsystems

### 1. Hostile Multi-Dialect ERP Catalog Ingestion & Sanitizer
Parse `data/merchant_catalog_hostile.csv` (`;`-delimited) and handle all real-world merchant feed hazards:
- **Mixed Number Locales:** German comma decimals & dot thousand separators (`1.295,00`, `1,44`) alongside UK dot decimals & comma thousand separators (`1,580.00`, `2.88`). Convert all monetary values into **exact integer cents/pence** (zero IEEE-754 float math for money!).
- **Price Semantics:** Note carefully whether catalog prices are per pack or per unit/m²:
  - For `PK`/`KTN` tile boxes where `list_price_raw` is per `m²` vs per pack: **Rule for this benchmark:** `wholesale_cost_raw` and `list_price_raw` in `merchant_catalog_hostile.csv` are **per `opentrans_unit` pack** *except* when `category == "TILES"` and `opentrans_unit in ("PK", "KTN")`, where merchants list prices **per `1.00 m²`** (so 1 box net list price = `round_half_up(price_per_m2_cents * pack_coverage_m2)`), whereas `PA` (pallet) prices are already for the full pallet! Exact rounding order (half-up at each step): `pack_list_cents = round_half_up(price_per_m2_cents * pack_coverage_m2)` (for `TILES` in `PK`/`KTN`, else `list_price_cents`), `unit_net_cents = round_half_up(pack_list_cents * (10000 - total_discount_bps) / 10000)`, `line_net_cents = packs * unit_net_cents`, `vat_cents = round_half_up(subtotal_net_cents * vat_rate_bps / 10000)`. Coupled consumption (`NEEDS:...`) is computed on `required_qty_with_waste` (or board count for `BOARD`).
- **Mojibake & Security Sanitization:** Repair common UTF-8-as-Latin1 mojibake (`Ã¶` → `ö`, `Ã¤` → `ä`, `Ã¼` → `ü`) in display names, neutralize spreadsheet formula-injection prefixes (`=`, `+`, `-`, `@` on text fields) on any CSV/report export, quarantine invalid SKUs (negative prices, unknown `opentrans_unit` outside `{MTK, MTR, PCE, PK, KTN, PA, PAL, KGM, LTR}`), and on duplicate `ean13` collisions always resolve to the `ACTIVE` SKU over `DISCONTINUED`.

### 2. Constrained Integer Pack Knapsack & Margin-Floor Solver
For each valid thread in `whatsapp_event_streams.json`:
- **Waste & Coupled System Rules:** Apply requested lay-pattern waste (`10%` straight, `15%` diagonal) before pack rounding. Automatically expand `coupled_rule` dependencies from the catalog (e.g., `NEEDS:ADH_C2TE_4.2KG_M2` computed on total delivered/gross tile m² or net+waste m² — check consistency and document your invariant, `NEEDS:ADH_S1_5.3KG_M2+CLIPS_28_M2`, `NEEDS:UK_DRY_SCREWS_32_BOARD`).
- **Cost-Minimal Multi-Pack Selection:** When multiple active pack sizes satisfy a required material class (e.g., `5 kg` vs `25 kg` adhesive bags, `20 kg` vs `5 kg` Mapei bags, or `1.44 m²` boxes vs `51.84 m²` pallet + remaining boxes, accounting for `tier_packs_threshold` bulk discounts), solve for the **lowest net cost integer pack combination** covering `>= required_qty` (never fractional packs!).
- **Hard 18.00% Merchant Margin Floor (`1800 bps`):**
  - After applying `tier_discount_bps` and `contractor_tier_discount_bps`, every line MUST satisfy `(line_net_cents - line_wholesale_cost_cents) * 10000 >= 1800 * line_net_cents`.
  - If stacked discounts breach `18.00%`, clamp the effective price up to the minimum cent preserving `>= 18.00%` margin and emit `MARGIN_FLOOR_CLAMPED`.
- **Tax Rules:** `19%` (`DE`), `20%` (`UK`). `0%` Reverse Charge (`§13b UStG`) is ONLY legal when `reverse_charge_claimed == true` **AND** `transaction_mode == "SUBCONTRACTOR_SUPPLY_AND_INSTALL_13B_VERIFIED"`. Pure material counter pickup/delivery (`MERCHANT_COUNTER_MATERIAL_ONLY` / `MERCHANT_DELIVERY_MATERIAL_ONLY`) MUST charge full statutory VAT even if the contractor demands §13b!

### 3. Causal Multi-Turn Event Reducer & Field-Level Provenance Locks
Process `whatsapp_event_streams.json` with production distributed-systems semantics:
- **Idempotency:** Deduplicate repeated `event_id` webhook retries.
- **Causal / Timestamp Ordering:** Reorder out-of-order network arrivals by `seq_ts` before reducing state.
- **Optimistic Concurrency & `USER_LOCKED` Provenance:** `CRAFTSMAN_UI_LOCK_EDIT` locks specific fields (`locked_unit_price_cents`, `locked_deposit_cents`, etc.) on a SKU. Reject `STALE_AGENT_PATCH` events whose `base_revision` predates a lock edit. Subsequent `VOICE_DELTA` edits (quantity change, line removal) must update unlocked quantities/coupled items while preserving `USER_LOCKED` prices/deposits.
- **Cost-Hike Conflict Gate:** If a `CATALOG_COST_HIKE` pushes a `USER_LOCKED` unit price below the `18.00%` margin floor, block `ORDER_CHECKOUT_ATTEMPT` with `LOCKED_PRICE_MARGIN_CONFLICT`.

### 4. Two-Layer Evaluator on `evaluation_traces_18.json`
Build the two-layer grading pipeline:
- **Layer 1 (Deterministic Invariant Verifier):** Exact cent totals, integer pack constraints, idempotency, SKU liveness/existence, margin floor, user-lock provenance, market VAT & §13b legality, CSV formula-injection blocking, and pack-optimality check.
- **Layer 2 (Structured LLM-as-a-Judge + Deterministic Fallback/Cache):** Semantic evaluation with strict JSON schema output (plus cached/deterministic replay so CI is fast and flake-free) detecting *Geometry Contradictions* (`3.20m × 4.00m` vs `26 m²`), *Ambiguous Entity Silent Guesses* (2 active Grohe Eurosmart mixers), *Out-of-Catalog Hallucinations*, and *Multi-Turn Delta Omissions*, with latency & token/cost tracking.
- Output `artifacts/trace_verdicts.json` classifying all 18 traces (`TR-01` .. `TR-18`) with `verdict: "PASS" | "FAIL"`, primary `failure_code`, Layer-1 Violations, and Layer-2 Scores (`0–100`).

### 5. Self-Proving 15-Fault Metamorphic Mutation Harness
Implement a `--self-test-mutations` command that programmatically clones passing golden solutions, injects **15 distinct fault classes** (fractional pack, 1-cent VAT drift, duplicate webhook leak, stale-patch lock overwrite, sub-18% margin leak, illegal §13b material-only 0% VAT, discontinued EAN binding, CSV formula-injection leak, hallucinated SKU, silent ambiguous-SKU guess, missed geometry contradiction, dropped multi-turn removal, wrong UK/DE VAT rate, suboptimal 5kg-bag spam, coupled-adhesive omission), runs them through your Two-Layer Evaluator, and asserts a **`15/15` (100%) mutation kill rate** (non-zero exit code if any mutant survives).

---

## Submission (Within 120 Minutes)

Reply to the challenge email (or share a GitHub repo link + zip) containing:
1. Full source code + automated tests (`npm run eval` or `python run_eval.py` must run cleanly in `< 30s`).
2. Generated `artifacts/solved_threads.json`, `artifacts/trace_verdicts.json`, and `artifacts/mutation_report.md`.
3. Short `ARCHITECTURE.md` (max 1 page) explaining how you keep pre-deploy regression across **500+ scenarios under 2 minutes and < €3/run** without LLM-Judge flakiness.

Good luck — have fun pushing your AI stack to the limit!
