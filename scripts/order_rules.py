"""Which order rule needs the least stock for the same service? The test behind docs/orders.md.

    python scripts/order_rules.py train.parquet eval.parquet      # FreshRetailNet-50K, about 1 minute
    python scripts/order_rules.py                                 # made-up brands with known true demand

Every rule orders once a week, waits lead_time days, and has one knob (how much safety).
The knob is tuned to a 95% fill rate on an early window, frozen, and used once on a later one.
At each order day a rule sees only the days before it, and recovered demand is re-estimated
from those days only.

On FreshRetailNet the demand served is our own recovered estimate, because true demand was never
recorded. That favours rules fed with recovered demand. The made-up brands have hidden true demand
that recovery does not see, so they are the independent check.
"""

import sys
import warnings

import numpy as np

from quick_commerce import data, engine, orders

warnings.simplefilter("ignore", RuntimeWarning)
LEAD, EVERY, FILL = 5, 7, 0.95
HORIZON = LEAD + EVERY


def spread(y: np.ndarray) -> np.ndarray:
    """How far demand over a horizon has landed from the 14-day average before it (rms, last 28 origins)."""
    y = np.nan_to_num(y)
    T = y.shape[1]
    c = np.cumsum(np.pad(y, ((0, 0), (1, 0))), axis=1)
    t = np.arange(max(orders.LEVEL_DAYS, T - HORIZON - 27), T - HORIZON + 1)
    err = c[:, t + HORIZON] - c[:, t] - (c[:, t] - c[:, t - orders.LEVEL_DAYS]) / orders.LEVEL_DAYS * HORIZON
    return np.sqrt((err ** 2).mean(axis=1))


def cover_equivalent(history, days):
    """Safety as a multiple of each item's own spread, written as a level so that replay() can run it."""
    def at(knob):
        out = {}
        for t in days:
            y = history[t]
            target = np.nan_to_num(orders.daily_level(y)) * HORIZON + knob * spread(y)
            out[t] = target / HORIZON
        return out
    return at


def tune(fn):
    lo, hi = 0.0, 30.0
    while hi - lo > 0.01:
        mid = (lo + hi) / 2
        lo, hi = (lo, mid) if fn(mid)["fill_rate"] >= FILL else (mid, hi)
    return hi


def compare(p: data.Panel, truth: np.ndarray, tune_days: list[int], test_days: list[int], ends: tuple[int, int]) -> None:
    ids, g = orders.location_groups(p, "city")
    n = len(ids)
    actual = orders.to_locations(truth, g, n)
    sales = orders.to_locations(p.sales, g, n)
    rec = {t: orders.to_locations(engine.recover_demand(engine.head(p, t)), g, n) for t in tune_days + test_days}
    raw = {t: sales[:, :t] for t in tune_days + test_days}
    print(f"{n:,} SKU x city pairs, {np.nansum(actual):,.0f} units. Tuned on days {tune_days[0]}-{ends[0]}, "
          f"tested on days {test_days[0]}-{ends[1]}.")
    print("| rule | knob | fill rate | stock, days of demand | SKU x city pairs served 95% |\n|---|---:|---:|---:|---:|")

    def row(name, run, knob=None):
        k = tune(lambda x: run(x, tune_days, ends[0])) if knob is None else knob
        r = run(k, test_days, ends[1])
        print(f"| {name} | {k:.2f} | {r['fill_rate']:.1%} | {r['stock_days']:.1f} | {r['items_at_95']:.0%} |")

    def cover(h):
        return lambda k, days, end: orders.replay(actual, {t: orders.daily_level(h[t]) for t in days}, LEAD, EVERY, k, end)

    def by_spread(h):
        return lambda k, days, end: orders.replay(actual, cover_equivalent(h, days)(k), LEAD, EVERY, 0, end)

    row("days of cover on sales (a careful manager)", cover(raw))
    row("days of cover on recovered demand", cover(rec))
    row("same, at least 1 safety day (what the brief uses)", cover(rec), knob=max(orders.MIN_SAFETY_DAYS, tune(
        lambda k: cover(rec)(k, tune_days, ends[0]))))
    row("same, default safety, not tuned", cover(rec), knob=orders.DEFAULT_SAFETY_SHARE * HORIZON)
    row("safety by each SKU's own spread, recovered demand", by_spread(rec))
    print()


if __name__ == "__main__":
    if len(sys.argv) > 1:
        panel = data.load_freshretailnet(*sys.argv[1:])
        compare(panel, engine.recover_demand(panel), [34, 41, 48, 55], [62, 69, 76, 83, 90], (62, 97))
    else:
        for seed in (21, 22, 23):
            panel, truth = data.synthetic(days=98, seed=seed)
            compare(panel, truth, [34, 41, 48, 55], [62, 69, 76, 83, 90], (62, 97))
