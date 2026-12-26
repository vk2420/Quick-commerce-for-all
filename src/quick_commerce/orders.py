"""How much to order today for each SKU and location, and why.

One rule, easy to say out loud: the stock must last until the *next* order arrives. If you
order every ``order_every`` days and an order takes ``lead_time`` days, then

    target = daily demand x (lead_time + order_every + safety_days)
    order  = target - (on hand + on order), in whole cases, at least the minimum order,
             and never more than can be sold before the shelf life gets too short

``daily demand`` is the mean of the last 14 listed days of recovered demand, so days when the
shelf was empty do not pull it down. ``safety_days`` is learnt by replaying the rule on the
brand's own past (``tune_safety``) when there is enough of it. Cleverer safety stock formulas
were tried on open data and did not beat this one: see docs/orders.md.
"""

from __future__ import annotations

import warnings

import numpy as np
import pandas as pd

from . import engine
from .data import Panel
from .importer import as_text, to_number

LEVEL_DAYS = 14
DEFAULT_SAFETY_SHARE = 0.22       # of lead_time + order_every, when the brand's own past is too short to learn from
MIN_SAFETY_DAYS = 1.0             # never plan for less than one late day, whatever the replay says (a judgement)
MIN_SHELF_LIFE_LEFT = 0.30        # share of shelf life the shopper must still get (see docs/orders.md)
SETTINGS = ("lead_time", "case_pack", "moq", "shelf_life_days")
KEY = ["item", "location"]


# ------------------------------------------------------------------ demand per item and location
def location_groups(panel: Panel, level: str) -> tuple[pd.DataFrame, np.ndarray]:
    """(item, location) rows and, for each series of the panel, the row it belongs to."""
    k = pd.DataFrame({"location": panel.keys[level].astype(str), "item": panel.keys["product"].astype(str)})
    g = k.groupby(["location", "item"], sort=True).ngroup().to_numpy()
    return k.drop_duplicates().sort_values(["location", "item"]).reset_index(drop=True)[["item", "location"]], g


def to_locations(a: np.ndarray, group: np.ndarray, n: int) -> np.ndarray:
    """Sum series to locations. A day with no listed series stays NaN: not listed is not zero demand."""
    out = np.zeros((n, a.shape[1]))
    seen = np.zeros((n, a.shape[1]), bool)
    np.add.at(out, group, np.nan_to_num(a))
    np.logical_or.at(seen, group, ~np.isnan(a))
    return np.where(seen, out, np.nan)


def daily_level(y: np.ndarray, days: int = LEVEL_DAYS) -> np.ndarray:
    """Mean of the listed days among the last `days`; NaN if the item was not listed on any of them."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        return np.nanmean(y[:, -days:], axis=1)


# --------------------------------------------------------------- replay the rule on the past
def replay(actual: np.ndarray, levels: dict[int, np.ndarray], lead_time: int, order_every: int,
           safety_days: float, end: int) -> dict:
    """Run the rule from the first order day to `end` and measure what it would have done.

    levels: order day -> daily demand per item as known that morning. The shelf starts at the target,
    and the first `order_every` days are not scored. Unserved demand is lost.
    """
    start = min(levels)
    cover = lead_time + order_every + safety_days
    y = np.nan_to_num(actual[:, start:end])
    n, days = y.shape
    arrive = np.zeros((n, days + lead_time + 1))
    on_hand = np.nan_to_num(levels[start]) * cover
    on_order = np.zeros(n)
    demand, served, stock = np.zeros(n), np.zeros(n), np.zeros(n)
    for i in range(days):
        on_hand = on_hand + arrive[:, i]
        on_order = on_order - arrive[:, i]
        if start + i in levels:
            q = np.maximum(np.ceil(np.nan_to_num(levels[start + i]) * cover - on_hand - on_order - 1e-9), 0)
            if lead_time == 0:
                on_hand = on_hand + q
            else:
                arrive[:, i + lead_time] += q
                on_order = on_order + q
        sold = np.minimum(on_hand, y[:, i])
        on_hand = on_hand - sold
        if i >= order_every:
            demand += y[:, i]
            served += sold
            stock += on_hand
    total = max(float(demand.sum()), 1e-9)
    has = demand > 0
    return {"fill_rate": float(served.sum()) / total, "stock_days": float(stock.sum()) / total,
            "items_at_95": float((served[has] / demand[has] >= 0.95).mean()) if has.any() else float("nan")}


def tune_safety(actual: np.ndarray, levels: dict[int, np.ndarray], lead_time: int, order_every: int,
                fill_rate: float, end: int) -> float:
    """Fewest safety days (0 to 30, to 0.1) that would have served `fill_rate` of the units in the replay."""
    lo, hi = 0.0, 30.0
    if replay(actual, levels, lead_time, order_every, lo, end)["fill_rate"] >= fill_rate:
        return 0.0
    while hi - lo > 0.05:
        mid = (lo + hi) / 2
        ok = replay(actual, levels, lead_time, order_every, mid, end)["fill_rate"] >= fill_rate
        lo, hi = (lo, mid) if ok else (mid, hi)
    return round(float(hi), 1)


def learn_safety(panel: Panel, group: np.ndarray, actual: np.ndarray, lead_time: int, order_every: int,
                 fill_rate: float) -> float | None:
    """tune_safety on this brand's last four weeks. Each order day sees only the days before it.
    None if there are fewer than 21 days before that window."""
    T = actual.shape[1]
    start = T - 28 - order_every
    if start < 21:
        return None
    levels = {}
    for t in range(start, T, order_every):
        known = engine.recover_demand(engine.head(panel, t)) if panel.stock_known else panel.sales[:, :t]
        levels[t] = daily_level(to_locations(known, group, len(actual)))
    return max(MIN_SAFETY_DAYS, tune_safety(actual, levels, lead_time, order_every, fill_rate, T))


# ------------------------------------------------------------------------ stock file
def check_stock(stock: pd.DataFrame, ids: pd.DataFrame, missing_is_zero: bool = False) -> tuple[pd.DataFrame, list[str]]:
    """Stock rows that can be ordered on, and a plain warning for everything that cannot.

    Unknown stock is not zero stock. A series with no row, a blank or negative quantity,
    or two rows for the same item and location is left out, so no order is built on a guess.
    ``missing_is_zero`` is for exports that leave out items with no stock: only series with
    no row at all are then read as empty.
    """
    need = [c for c in ("item", "on_hand") if c not in stock.columns]
    if need:
        raise ValueError(f"stock file is missing columns: {need} (expected item, location, on_hand, on_order)")
    key, warnings = KEY, []
    st = stock.copy()
    st["location"] = as_text(st["location"]) if "location" in st.columns else "all"
    st["item"] = as_text(st["item"])
    if "on_order" not in st.columns:
        st["on_order"] = 0
        warnings.append("stock file has no on_order column; open orders were read as 0, so an order that is already out would be placed twice (see --open-orders)")
    st["on_hand"] = to_number(as_text(st["on_hand"]))
    blank = as_text(st["on_order"]) == ""
    st["on_order"] = to_number(as_text(st["on_order"])).mask(blank, 0.0)
    if blank.any():
        warnings.append(f"{int(blank.sum())} stock rows have no open-order quantity; read as 0. If a purchase order is "
                        "already out, add it with --open-orders or it will be ordered twice")
    known = st.merge(ids[key].astype(str).drop_duplicates(), on=key, how="inner")
    extra = len(st) - len(known)

    def names(d: pd.DataFrame) -> str:
        shown = [f"{r.item} at {r.location}" for r in d.head(3).itertuples()]
        return ", ".join(shown) + (", ..." if len(d) > 3 else "")

    dup = known.duplicated(key, keep=False)
    finite = np.isfinite(known[["on_hand", "on_order"]]).all(axis=1)
    negative = (known[["on_hand", "on_order"]] < 0).any(axis=1)
    for bad, why in ((dup, "more than one stock row"), (~dup & ~finite, "a blank or unreadable quantity"),
                     (~dup & finite & negative, "negative stock")):
        d = known[bad].drop_duplicates(key)
        if len(d):
            warnings.append(f"{len(d)} item-locations have {why}; not ordered: {names(d)}")
    usable = known[~dup & finite & ~negative]
    absent = ids[key].astype(str).merge(known[key].drop_duplicates(), on=key, how="left", indicator=True)
    absent = absent[absent["_merge"] == "left_only"][key]
    if len(absent) and missing_is_zero:
        usable = pd.concat([usable, absent.assign(on_hand=0.0, on_order=0.0)], ignore_index=True)
        warnings.append(f"{len(absent)} of {len(ids)} item-locations are not in the stock file; read as zero stock, as asked")
    elif len(absent):
        warnings.append(f"{len(absent)} of {len(ids)} item-locations are not in the stock file; stock unknown, "
                        f"not ordered: {names(absent)}")
    if extra:
        warnings.append(f"{extra} stock rows match nothing in the sales history; check item and location names")
    return usable[key + ["on_hand", "on_order"]], warnings


# ------------------------------------------------------------------------ the plan
def _settings(ids: pd.DataFrame, products: pd.DataFrame | None, lead_time: int) -> tuple[pd.DataFrame, list[str]]:
    """lead_time, case_pack, moq and shelf_life_days per row: from the products file, else the defaults."""
    out = pd.DataFrame({"lead_time": float(lead_time), "case_pack": 1.0, "moq": 0.0, "shelf_life_days": np.inf}, index=ids.index)
    notes = []
    if products is None:
        return out, notes
    pr = products.copy()
    pr["product"] = as_text(pr["product"])
    if (d := pr["product"].duplicated()).any():
        raise ValueError(f"products file lists {pr.loc[d, 'product'].iloc[0]!r} more than once")
    pr = pr.set_index("product").reindex(ids["item"])
    for c in SETTINGS:
        if c not in pr:
            continue
        cell = as_text(pr[c])
        given = (cell != "").to_numpy()
        v = to_number(cell).to_numpy()
        bad = given & ~(v >= (1 if c in ("case_pack", "shelf_life_days") else 0))
        if bad.any():
            raise ValueError(f"products file: {c} {cell[bad].iloc[0]!r} for {ids['item'][bad].iloc[0]} is not usable")
        out.loc[given, c] = v[given]
        if not given.all():
            shown = out.loc[~given, c].iloc[0]
            notes.append(f"{ids['item'][~given].nunique()} SKUs have no {c} in the products file; "
                         + ("no shelf-life limit used" if np.isinf(shown) else f"used {shown:g}"))
    out["lead_time"] = np.ceil(out["lead_time"])
    return out, notes


def plan(panel: Panel, demand: np.ndarray, stock: pd.DataFrame, level: str = "city", lead_time: int = 3,
         order_every: int = 7, fill_rate: float = 0.95, safety_days: float | None = None,
         products: pd.DataFrame | None = None, open_orders: pd.DataFrame | None = None,
         missing_is_zero: bool = False) -> tuple[pd.DataFrame, dict]:
    """(one row per item and location with stock, what was assumed). order_qty is 0 where nothing is needed."""
    if lead_time < 0 or order_every < 1 or not 0 < fill_rate < 1 or (safety_days is not None and safety_days < 0):
        raise ValueError("need lead_time >= 0, order_every >= 1, fill_rate between 0 and 1, safety_days >= 0")
    ids, group = location_groups(panel, level)
    actual = to_locations(demand, group, len(ids))
    ids["daily_demand"] = daily_level(actual)
    warn: list[str] = []
    if open_orders is not None:
        stock = _add_open_orders(stock, open_orders, warn)
    st, w = check_stock(stock, ids, missing_is_zero)
    warn += w
    df = ids.merge(st, on=KEY, how="inner")
    if (gone := int(df["daily_demand"].isna().sum())):
        warn.append(f"{gone} item-locations with stock were not listed in the last {LEVEL_DAYS} days; not ordered")
        df = df[df["daily_demand"].notna()].reset_index(drop=True)
    settings, notes = _settings(df[KEY], products, lead_time)
    warn += notes
    df = pd.concat([df, settings], axis=1)
    young = (~np.isnan(actual[:, -LEVEL_DAYS:])).sum(axis=1)
    if (k := int(((young > 0) & (young < 7)).sum())):
        warn.append(f"{k} item-locations have under 7 days of recent sales; their daily demand is a rough guess")

    safety: dict[int, float] = {}
    learnt = safety_days is None
    for lt in sorted(df["lead_time"].unique()):
        got = learn_safety(panel, group, actual, int(lt), order_every, fill_rate) if learnt else safety_days
        if got is None:
            learnt, got = False, round(DEFAULT_SAFETY_SHARE * (lt + order_every), 1)
        safety[int(lt)] = got
    df["safety_days"] = df["lead_time"].map(lambda v: safety[int(v)])
    df["position"] = df["on_hand"] + df["on_order"]
    d = df["daily_demand"]
    df["cover_days"] = np.where(d > 0, df["position"] / d.where(d > 0, 1), np.inf)
    df["target_days"] = df["lead_time"] + order_every + df["safety_days"]
    sellable = np.floor(df["shelf_life_days"] * (1 - MIN_SHELF_LIFE_LEFT))
    df["max_days"] = df["lead_time"] + sellable
    capped = df["max_days"] < df["target_days"]
    need = np.maximum(d * np.minimum(df["target_days"], df["max_days"]) - df["position"], 0)
    pack = df["case_pack"]
    up = np.ceil(np.maximum(need, np.where(need > 0, df["moq"], 0)) / pack - 1e-9)
    room = np.floor(np.where(np.isfinite(df["max_days"]), np.maximum(d * df["max_days"] - df["position"], 0), np.inf) / pack + 1e-9)
    cases = np.minimum(np.maximum(up, 0), room)
    held = (need > 0) & (cases * pack < np.maximum(df["moq"], pack))     # the smallest order would outlast the shelf life
    cases = np.where(held, 0, cases)
    df["cases"] = cases
    df["order_qty"] = np.round(cases * pack, 6)
    if products is not None and "unit_cost" in products:
        pr = products.assign(product=as_text(products["product"])).set_index("product")["unit_cost"]
        df["order_value"] = df["order_qty"] * to_number(df["item"].map(pr))
    if held.any():
        h = df[held]
        warn.append(f"{len(h)} item-locations need stock but the smallest order allowed would outlast the shelf life; "
                    f"not ordered: " + ", ".join(f"{r.item} at {r.location}" for r in h.head(3).itertuples()))
    df["urgent"] = (df["cover_days"] < df["lead_time"]) & (d > 0)
    df["because"] = [_because(r, order_every, bool(c)) for r, c in zip(df.itertuples(), capped)]
    info = {"lead_time_days": lead_time, "order_every_days": order_every, "fill_rate": fill_rate,
            "safety_days": safety, "safety_from": "your setting" if safety_days is not None else (
                "a replay of your last 4 weeks (at least 1 day)" if learnt else "a default; too little history to learn it"),
            "warnings": warn}
    df = df.sort_values(["urgent", "order_qty"], ascending=False).reset_index(drop=True)
    return df, info


def _add_open_orders(stock: pd.DataFrame, open_orders: pd.DataFrame, warn: list[str]) -> pd.DataFrame:
    need = {"item", "location", "qty"} - set(open_orders.columns)
    if need:
        raise ValueError(f"open orders file is missing columns: {sorted(need)} (expected item, location, qty)")
    o = open_orders.assign(item=as_text(open_orders["item"]), location=as_text(open_orders["location"]),
                           qty=to_number(as_text(open_orders["qty"])))
    if (~(o["qty"] >= 0)).any():
        raise ValueError("open orders file has quantities that are blank, negative or not numbers")
    o = o.groupby(KEY)["qty"].sum()
    key = pd.MultiIndex.from_arrays([stock["item"].astype(str), stock["location"].astype(str) if "location" in stock else ["all"] * len(stock)])
    lost = o[~o.index.isin(key)]
    if len(lost):
        warn.append(f"{len(lost)} open orders match no row in the stock file and were not counted, first {' at '.join(lost.index[0])}")
    # The file is the full list of what is on its way, so it replaces the stock file's own column.
    return stock.assign(on_order=o.reindex(key).fillna(0).to_numpy())


def _because(r, order_every: int, capped: bool) -> str:
    why = (f"{r.on_hand:,.0f} on hand + {r.on_order:,.0f} on order = {r.cover_days:.1f} days at {r.daily_demand:,.1f} a day; ")
    if r.daily_demand <= 0:
        return f"{r.on_hand:,.0f} on hand + {r.on_order:,.0f} on order, nothing sold in the last {LEVEL_DAYS} days"
    why += (f"it must last {r.target_days:.1f} days ({r.lead_time:.0f} to arrive + {order_every} until the next order arrives "
             f"+ {r.safety_days:.1f} safety)")
    if capped:
        why += f", cut to {r.max_days:.0f} days by the {r.shelf_life_days:.0f}-day shelf life"
    if r.order_qty and (r.case_pack > 1 or r.moq > 0):
        why += f"; {r.cases:,.0f} cases of {r.case_pack:,.0f}" if r.case_pack > 1 else ""
        why += f", minimum order {r.moq:,.0f}" if r.moq > 0 else ""
    return why
