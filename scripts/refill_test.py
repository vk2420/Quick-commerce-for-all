"""Does the midday refill check beat simple rules? A replay on FreshRetailNet-50K.

    python scripts/refill_test.py train.parquet eval.parquet [--end 97] [--at 12]

--end is the day the replayed week stops at (97 = the held-out last week, 90 = the
week before it). The design was picked on weeks that end at day 90 or earlier;
the held-out week was scored once, after it was fixed.
"""

from __future__ import annotations

import argparse
import json

from quick_commerce import intraday


def main() -> None:
    a = argparse.ArgumentParser()
    a.add_argument("files", nargs="+")
    a.add_argument("--end", type=int)
    a.add_argument("--at", type=int, default=12)
    a = a.parse_args()
    b = intraday.backtest(intraday.load_freshretailnet_hours(*a.files), intraday.Settings(at=a.at), end=a.end)
    print(intraday.backtest_markdown(b))
    print(json.dumps({k: v for k, v in b.items() if k != "lists"}, indent=2))


if __name__ == "__main__":
    main()
