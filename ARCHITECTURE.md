# CraftFox architecture

The offline CLI solves 12 event streams, verifies 18 independent candidates and tests the verifier against 15 injected faults. Runtime requires Python 3.10+ and the standard library.

### From events to a billable basket

**Ingestion and intent.** The catalog parser converts DE/UK money to integer cents, repairs names, quarantines invalid rows and keeps active packaging variants. EAN checksums fail on 96 of 105 rows, so status decides liveness. CSV text is escaped at export. Speech uses hand-annotated intents keyed by transcript and extraction version. Changed text prompts clarification. Barcodes resolve directly.

**State.** Deduplicate by event ID, then sort by timestamp. Locks keep their event and revision per field. Reject patches older than a lock. Quantity edits recompute materials. Price changes are thread-local. An unsafe lock requires intervention and blocks checkout at the attempt. Blocked or ambiguous responses have no billable lines.

**Pricing.** Only tile PK/KTN list and wholesale prices convert from m². Round half-up at pack conversion, after additive tier and contractor discounts, then once for subtotal VAT. Use integer ceiling division for the 18% floor. A pinned SKU keeps its price without discounts or clamping. Deposits stay outside VAT. Apply 19% DE or 20% UK, with zero only for a verified, claimed DE subcontractor installation.

Check coverage units before waste. MTK, tile packs, pallets and boards cover area. MTR and skirting cover length. Incompatible requests need clarification. Combine Decimal demand after waste. Derive dependencies once from that demand or purchased board count. Explicit counts stay fixed. Enumerate through the larger of the coverage ceiling and each SKU's tier threshold. Beyond both bounds removing one pack preserves coverage and the tier. Minimize net cents, then excess and pack count.

### Independent verification

Layer 1 checks the candidate's own arithmetic, tax, active SKUs, locks, margin, export, coverage and repriced cost. A documented precedence in `evaluator.py` selects one cause while retaining secondary failures. Layer 2 checks geometry (10% tolerance), ambiguous choices, unsupported products and edits. Neither IDs nor summaries determine grades. A model cannot clear deterministic failures. Each mutant must change a passing public trace and trigger its designated code and layer.

### 500+ scenarios below two minutes and €3

**CI runs offline.** A cold local run of `python scripts/bench.py` solved 540 distinct structured requests and graded 1,080 responses in 3.6 seconds at €0 model spend. It checks each correct basket and one missing dependency across six EAN families. This measures structured regression throughput, excluding live language inference.

**Optional live review.** Cache by semantic inputs, catalog, mode, model, schema and rubric. Validate every result. Stop starting calls after 90 seconds or when the next reservation exceeds €2.90. A 15-second request timeout and deterministic fallback limit disruption. Usage estimates assume €3/€15 per million input/output tokens. These are planning limits. CI relies on the measured offline path.
