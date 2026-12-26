import numpy as np
import pandas as pd
import pytest

from quick_commerce import brief, data, engine, orders


def panel(units, days=70, items=("A",), listed_from=None):
    dates = pd.date_range("2026-01-05", periods=days)
    df = pd.DataFrame([{"date": d, "city": "C", "store": "S", "product": p, "category": "all", "units": units, "oos_hours": 0.0}
                       for p in items for i, d in enumerate(dates) if not (listed_from and p in listed_from and i < listed_from[p])])
    return data.from_sales(df, "t", [], [])


def go(p, stock, **kw):
    st = pd.DataFrame(stock, columns=["item", "location", "on_hand", "on_order"])
    df, info = orders.plan(p, engine.recover_demand(p), st, **{"lead_time": 3, "order_every": 7, "safety_days": 2, **kw})
    return df.set_index("item"), info


def products(**kw):
    return pd.DataFrame([{"product": "A", **kw}])


def test_order_covers_until_the_next_one_arrives():
    df, _ = go(panel(10), [("A", "C", 25, 5)])
    assert df.loc["A", "order_qty"] == 10 * (3 + 7 + 2) - 30
    assert "3 to arrive + 7 until the next order arrives + 2.0 safety" in df.loc["A", "because"]
    assert not df.loc["A", "urgent"] and go(panel(10), [("A", "C", 25, 0)])[0].loc["A", "urgent"]
    assert go(panel(10), [("A", "C", 500, 0)])[0].loc["A", "order_qty"] == 0


def test_cases_and_minimum_order():
    df, _ = go(panel(10), [("A", "C", 25, 5)], products=products(case_pack=24, moq=0, lead_time=3))
    assert df.loc["A", "order_qty"] == 96 and df.loc["A", "cases"] == 4
    assert go(panel(10), [("A", "C", 25, 5)], products=products(case_pack=24, moq=200))[0].loc["A", "order_qty"] == 216
    # nothing needed: the minimum order does not create an order
    assert go(panel(10), [("A", "C", 500, 0)], products=products(moq=200))[0].loc["A", "order_qty"] == 0


def test_lead_time_per_sku_and_bad_settings_are_refused():
    df, _ = go(panel(10), [("A", "C", 0, 0)], products=products(lead_time=10))
    assert df.loc["A", "order_qty"] == 190
    for bad in ({"case_pack": 0}, {"moq": -1}, {"shelf_life_days": "soon"}):
        with pytest.raises(ValueError, match="not usable"):
            go(panel(10), [("A", "C", 0, 0)], products=products(**bad))


def test_shelf_life_caps_the_order_and_holds_a_minimum_that_would_expire():
    df, _ = go(panel(10), [("A", "C", 0, 0)], products=products(shelf_life_days=10))
    assert df.loc["A", "order_qty"] == 10 * (3 + 7) and "shelf life" in df.loc["A", "because"]
    df, info = go(panel(10), [("A", "C", 0, 0)], products=products(shelf_life_days=10, moq=300))
    assert df.loc["A", "order_qty"] == 0 and "outlast the shelf life" in " ".join(info["warnings"])


def test_open_orders_are_not_ordered_twice():
    o = pd.DataFrame({"item": ["A", "TYPO"], "location": ["C", "C"], "qty": ["1,00", "5"]})
    with pytest.raises(ValueError, match="not numbers"):
        go(panel(10), [("A", "C", 20, np.nan)], open_orders=o)
    o["qty"] = ["100", "5"]
    df, info = go(panel(10), [("A", "C", 20, np.nan)], open_orders=o)
    assert df.loc["A", "order_qty"] == 0 and "match no row" in " ".join(info["warnings"])
    assert "ordered twice" in " ".join(go(panel(10), [("A", "C", 20, np.nan)])[1]["warnings"])


def test_a_new_listing_is_averaged_over_its_own_days():
    p = panel(10, items=("A", "B"), listed_from={"B": 65})
    df, info = go(p, [("A", "C", 0, 0), ("B", "C", 0, 0)])
    assert df.loc["B", "daily_demand"] == 10 and "under 7 days" in " ".join(info["warnings"])


def test_safety_is_learnt_from_the_past_only_and_falls_back_when_short():
    p, _ = data.synthetic(stores=5, products=8, days=70, seed=2)
    ids, _g = orders.location_groups(p, "city")
    st = ids.assign(on_hand=0, on_order=0)
    dem = engine.recover_demand(p)
    _, info = orders.plan(p, dem, st, safety_days=None)
    assert "replay" in info["safety_from"] and 1 <= info["safety_days"][3] < 30
    short = engine.head(p, 30)
    _, info = orders.plan(short, dem[:, :30], st, safety_days=None)
    assert "default" in info["safety_from"] and info["safety_days"][3] == pytest.approx(2.2)


def test_replay_by_hand():
    y = np.full((1, 21), 10.0)
    lv = {0: np.array([10.0]), 7: np.array([10.0]), 14: np.array([10.0])}
    r = orders.replay(y, lv, 2, 7, 0, 21)
    assert r["fill_rate"] == 1.0
    r = orders.replay(y * 2, lv, 2, 7, 0, 21)                 # demand is double what the rule believed
    assert r["fill_rate"] < 0.7
    assert orders.tune_safety(y * 2, lv, 2, 7, 0.95, 21) > 5


def test_luck_is_not_reported_as_a_change_and_a_real_change_is():
    rng = np.random.default_rng(0)
    df = pd.DataFrame([{"date": d, "city": "C", "store": "S", "product": f"P{i:03d}", "category": "all", "units": float(rng.poisson(8))}
                       for i in range(200) for d in pd.date_range("2026-01-05", periods=42)])
    quiet = brief.changes(data.from_sales(df, "t", [], []))
    assert quiet["compared"] == 200 and quiet["up"] + quiet["down"] <= 4
    last = df["date"] > df["date"].max() - pd.Timedelta(days=7)
    df.loc[last & (df["product"] == "P007"), "units"] *= 2
    assert "P007" in [r["item"] for r in brief.changes(data.from_sales(df, "t", [], []))["rows"] if r["direction"] == "up"]
