"""Compare the pruned search with an exhaustive reference on small, tiered orders."""
from dataclasses import replace
from decimal import Decimal
from itertools import product

import pytest

from craftfox import solver
from craftfox.money import ceil_int


def exhaustive(items, need, ctx):
    bounds = [range(int(p.sku in ctx.pinned_skus or p.sku in ctx.locked_prices_m2),
                    max(ceil_int(need / p.coverage), p.tier_threshold) + 1) for p in items]
    feasible = []
    for counts in product(*bounds):
        covered = sum(p.coverage * n for p, n in zip(items, counts))
        if covered >= need:
            cost = sum(solver.price_unit(p, n, ctx)[0] * n for p, n in zip(items, counts))
            feasible.append((cost, covered - need, sum(counts), counts))
    return min(feasible)[-1]


@pytest.mark.parametrize("discount", [0, 2200])
def test_search_matches_exhaustive_with_tiers_pins_and_ties(cat, discount):
    small = replace(cat.get("CF-ADH-NANO-05"), tier_threshold=5, tier_bps=2100)
    large = replace(cat.get("CF-ADH-NANO-25"), tier_threshold=3, tier_bps=1900)
    twin = replace(small, sku="twin")
    for items in ([small], [small, large], [large, small], [small, twin, large]):
        for ctx in (solver.PriceCtx(discount), solver.PriceCtx(discount, pinned_skus={small.sku}),
                    solver.PriceCtx(discount, locked_prices_m2={items[-1].sku: 2000})):
            for need in map(Decimal, ("0.1", "5", "24.99", "25", "25.01", "39", "65", "80")):
                chosen = solver.knapsack(items, need, ctx)
                by_sku = {c.product.sku: c.packs for c in chosen}
                assert tuple(by_sku.get(p.sku, 0) for p in items) == exhaustive(items, need, ctx)


def test_large_order_checks_only_linear_number_of_prices(cat, monkeypatch):
    # 5,000 m² plus 10% waste at 5.3 kg/m². Count work instead of measuring CI wall time.
    original = solver.price_unit
    calls = 0

    def counted(*args):
        nonlocal calls
        calls += 1
        assert calls < 5000
        return original(*args)

    monkeypatch.setattr(solver, "price_unit", counted)
    chosen = solver.knapsack(cat.class_members("ADH_S1", "DE"), Decimal(29150), solver.PriceCtx(0))
    assert [(c.product.sku, c.packs) for c in chosen] == [("CF-ADH-NANO-25", 1166)]
