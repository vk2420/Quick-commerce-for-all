"""Who should get the stock when the warehouse is short? The test behind docs/store-refill.md.

    python scripts/dispatch_rules.py train.parquet eval.parquet [--end 97]   # FreshRetailNet-50K, about 1 minute
    python scripts/dispatch_rules.py                                         # made-up brands with known demand

Each city is fed by one warehouse. The first table serves the sales as recorded, so no estimate of ours is
involved. The second serves recovered demand, which is our own estimate. 0.1 of the dataset's scaled units
counts as one piece.
"""

from __future__ import annotations

import argparse

import numpy as np

from quick_commerce import data, dispatch, engine


def main() -> None:
    a = argparse.ArgumentParser()
    a.add_argument("files", nargs="*")
    a.add_argument("--end", type=int)
    a.add_argument("--cover-days", type=float, help="use this instead of the learnt cover, to compare at more stock")
    a = a.parse_args()
    s = dispatch.Settings(cover_days=a.cover_days)
    if not a.files:
        for seed in (21, 22, 23):
            p, truth = data.synthetic(seed=seed)
            print(dispatch.replay_markdown(dispatch.replay(p, truth, s, demand_is="hidden true demand")), "\n")
        return
    p = data.load_freshretailnet(*a.files)
    p.sales = np.round(p.sales * 10)
    p.extras = {}
    for known in (False, True):
        p.stock_known = known
        actual = np.round(engine.recover_demand(p)) if known else p.sales
        print(dispatch.replay_markdown(dispatch.replay(p, actual, s, by_city=True, end=a.end)), "\n", flush=True)


if __name__ == "__main__":
    main()
