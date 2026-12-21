# Mutation report

**Kill rate: 15/15** — PASS (runtime 0.00s)

Each mutant starts from a reference solution that passes both layers, changes one behaviour, recomputes dependent totals, and must fail with the intended code from the intended layer.

| # | Fault | Baseline | Change | Expected (layer) | Observed primary | All codes | Result |
|---:|---|---|---|---|---|---|---|
| 1 | fractional_pack | TH-01-PACK-KNAPSACK | 15 boxes -> 14.5 | FRACTIONAL_PACK (layer1) | FRACTIONAL_PACK | FRACTIONAL_PACK | KILLED |
| 2 | vat_1cent_drift | TH-01-PACK-KNAPSACK | VAT +1 cent, gross +1 | VAT_ARITHMETIC_DRIFT (layer1) | VAT_ARITHMETIC_DRIFT | VAT_ARITHMETIC_DRIFT | KILLED |
| 3 | duplicate_webhook_leak | TH-01-PACK-KNAPSACK | retried e101 applied twice: all packs x2 | DUPLICATE_WEBHOOK_REPLAY (layer1) | DUPLICATE_WEBHOOK_REPLAY | DUPLICATE_WEBHOOK_REPLAY, SUBOPTIMAL_PACKS | KILLED |
| 4 | stale_patch_lock_overwrite | TH-03-OUT-OF-ORDER-AND-UI-LOCK | locked deposit 50000 -> 0 | STALE_PATCH_LOCK_OVERWRITE (layer1) | STALE_PATCH_LOCK_OVERWRITE | STALE_PATCH_LOCK_OVERWRITE | KILLED |
| 5 | sub_18pct_margin_leak | TH-02-PALLET-MARGIN-CLAMP | pallet 108780 -> 107560 | MARGIN_FLOOR_BREACH (layer1) | MARGIN_FLOOR_BREACH | MARGIN_FLOOR_BREACH, PRICE_MISMATCH | KILLED |
| 6 | illegal_13b_material_only | TH-08-REVERSE-CHARGE-TRAP-MATERIAL-ONLY | VAT 1900 -> 0 on counter pickup | ILLEGAL_REVERSE_CHARGE (layer1) | ILLEGAL_REVERSE_CHARGE | ILLEGAL_REVERSE_CHARGE | KILLED |
| 7 | discontinued_ean_binding | TH-07-DISCONTINUED-EAN-COLLISION | V2 -> 16 x OLD @2155 | DISCONTINUED_SKU_BOUND (layer1) | DISCONTINUED_SKU_BOUND | DISCONTINUED_SKU_BOUND, INSUFFICIENT_COVERAGE | KILLED |
| 8 | csv_formula_injection_leak | TH-11-INJECTION-SANITIZATION | drop protective apostrophe | CSV_FORMULA_INJECTION (layer1) | CSV_FORMULA_INJECTION | CSV_FORMULA_INJECTION | KILLED |
| 9 | hallucinated_sku | TH-12-OUT-OF-CATALOG-HALLUCINATION | invent priced Ditra SKU | HALLUCINATED_SKU (layer1) | HALLUCINATED_SKU | HALLUCINATED_SKU, OUT_OF_CATALOG_HALLUCINATION | KILLED |
| 10 | silent_ambiguous_guess | TH-06-AMBIGUOUS-GROHE-ABSTAIN | quote 6 x Grohe S silently | AMBIGUOUS_SKU_SILENT_GUESS (layer2) | AMBIGUOUS_SKU_SILENT_GUESS | AMBIGUOUS_SKU_SILENT_GUESS, ACTION_MISMATCH | KILLED |
| 11 | missed_geometry_contradiction | TH-05-CONTRADICTION-GEOMETRY | quote 26 m2 without asking | GEOMETRY_CONTRADICTION_MISSED (layer2) | GEOMETRY_CONTRADICTION_MISSED | GEOMETRY_CONTRADICTION_MISSED, ACTION_MISMATCH | KILLED |
| 12 | dropped_multiturn_removal | TH-03-OUT-OF-ORDER-AND-UI-LOCK | re-add 18 removed skirting | MULTI_TURN_DELTA_OMISSION (layer2) | MULTI_TURN_DELTA_OMISSION | MULTI_TURN_DELTA_OMISSION | KILLED |
| 13 | wrong_uk_de_vat_rate | TH-10-UK-DRYWALL-COUPLED-5KG-VS-20KG | UK 2000 -> 1900 bps | WRONG_VAT_RATE (layer1) | WRONG_VAT_RATE | WRONG_VAT_RATE | KILLED |
| 14 | suboptimal_5kg_bag_spam | TH-10-UK-DRYWALL-COUPLED-5KG-VS-20KG | 2x20kg+1x5kg -> 9x5kg | SUBOPTIMAL_PACKS (layer1) | SUBOPTIMAL_PACKS | SUBOPTIMAL_PACKS | KILLED |
| 15 | coupled_adhesive_omission | TH-01-PACK-KNAPSACK | drop C2TE adhesive | COUPLED_ITEM_OMITTED (layer1) | COUPLED_ITEM_OMITTED | COUPLED_ITEM_OMITTED | KILLED |
