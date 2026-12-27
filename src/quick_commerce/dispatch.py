"""What to send from the warehouse to each dark store on the next truck.

For owners who run several dark stores from one warehouse, or from one per city. One rule:

    each case goes to the store that would run out of that SKU first

until every store has ``cover_days`` of stock, or the warehouse has none left. Days of stock
are (on hand + on the way) / mean demand of the last 14 days, with stockout hours added back.
``cover_days`` is learnt from the site's own past days (``learn_cover``).

A ranking by the chance that each case sells, and a weekday forecast, were tried on open data
and did not beat this by enough to matter: see docs/store-refill.md. ``replay`` runs the same
trucks over past days next to other rules a manager could use.
"""

from __future__ import annotations

import warnings
from dataclasses import dataclass

import numpy as np
import pandas as pd

from . import data, engine, orders, workspace
from .importer import as_text, read_products, to_number

STEPS = 200                             # at most this many ranked steps per store x SKU
SUPPLY = (0.7, 0.9, 1.1)                # replay: warehouse supply as a share of recent demand


@dataclass
class Settings:
    arrives_in: int = 1                 # 1 = decided tonight, on the shelf before opening tomorrow
    every: int = 1                      # days between trucks
    fill_rate: float = 0.95             # share of units to serve when the warehouse has enough
    cover_days: float | None = None     # None: learn it

    def __post_init__(self):
        if self.arrives_in < 1 or self.every < 1:
            raise ValueError("arrives-in and every must be at least 1 day")
        if not 0 < self.fill_rate < 1 or (self.cover_days is not None and not self.cover_days > 0):
            raise ValueError("fill rate must be between 0 and 1, and cover days above 0")

    @property
    def horizon(self) -> int:
        """Days the store's stock plus this truck must last: until the truck after this one lands."""
        return self.arrives_in - 1 + self.every


def _known(p: data.Panel, t: int) -> np.ndarray:
    """Demand of the days before t, as it could be worked out on the morning of day t."""
    q = engine.head(p, t)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        return engine.recover_demand(q) if p.stock_known else q.sales


def learn_cover(demand: np.ndarray, s: Settings, origins: int = 14) -> float:
    """Fewest days of cover that would have served fill_rate of the units over the last `origins` trucks."""
    if s.cover_days is not None:
        return float(s.cover_days)
    T, H = demand.shape[1], s.horizon
    level, need = [], []
    for t in range(max(7, T - H - origins + 1), T - H + 1):
        level.append(np.nan_to_num(orders.daily_level(demand[:, :t])))
        need.append(np.nan_to_num(demand[:, t:t + H]).sum(1))
    if not level:
        raise ValueError(f"need at least {7 + H} days of sales to learn the cover; pass --cover-days")
    f, y = np.concatenate(level), np.concatenate(need)
    y = np.where(f > 0, y, 0)                                       # sales out of nowhere cannot be covered by any level
    lo, hi = float(H), 10.0 * H
    while hi - lo > 0.05:
        mid = (lo + hi) / 2
        lo, hi = (lo, mid) if np.minimum(mid * f, y).sum() >= s.fill_rate * y.sum() else (mid, hi)
    return round(hi, 1)


# ------------------------------------------------------------------------ the rule
def share_out(level: np.ndarray, have: np.ndarray, want: np.ndarray, pack: np.ndarray, source: np.ndarray, avail: np.ndarray,
              store: np.ndarray | None = None, limit: np.ndarray | None = None) -> np.ndarray:
    """Units to send per pair, whole cases: always the next case to the pair with the fewest days of stock.

    want: units asked for, in whole cases. source: row of `avail` (warehouse stock) that feeds each pair.
    limit: most units the truck can bring to each store. Ties go to the bigger seller.
    """
    n = len(level)
    cases = np.round(want / pack).astype(int)
    step = np.maximum(np.ceil(cases / STEPS), 1).astype(int)
    k = np.ceil(cases / step).astype(int)
    pair = np.repeat(np.arange(n), k)
    j = np.arange(len(pair)) - np.repeat(np.cumsum(k) - k, k)
    qty = np.minimum(step[pair], cases[pair] - j * step[pair]) * pack[pair]
    days = (have[pair] + j * step[pair] * pack[pair]) / np.maximum(level[pair], 1e-9)
    o = np.lexsort((pair, -level[pair], days))
    pair, qty = pair[o], qty[o]
    left = avail.astype(float).copy()
    sent = np.zeros(n)
    if limit is None:
        by = np.argsort(source[pair], kind="stable")                # each SKU's stock runs down its own queue
        pair, qty = pair[by], qty[by]
        src = source[pair]
        start = np.flatnonzero(np.r_[True, src[1:] != src[:-1]]) if len(src) else np.zeros(0, int)
        before = np.cumsum(qty) - qty
        before = before - np.repeat(before[start], np.diff(np.r_[start, len(src)]))
        got = np.clip(left[src] - before, 0, qty)
        np.add.at(sent, pair, np.floor(got / pack[pair] + 1e-9) * pack[pair])
        return sent
    room = limit.astype(float).copy()
    for i, q in zip(pair, qty):
        g = np.floor(min(q, left[source[i]], room[store[i]]) / pack[i] + 1e-9) * pack[i]
        if g > 0:
            sent[i] += g
            left[source[i]] -= g
            room[store[i]] -= g
    return sent


# ------------------------------------------------------------------------ the files
def check_warehouse(wh: pd.DataFrame, ids: pd.DataFrame, warn: list[str]) -> tuple[np.ndarray, np.ndarray, pd.DataFrame]:
    """(warehouse row of each pair or -1, units per row, the rows). With a `city` column each city has its own stock."""
    need = [c for c in ("item", "on_hand") if c not in wh.columns]
    if need:
        raise ValueError(f"warehouse file is missing columns: {need} (expected item, on_hand, and city if each city has its own warehouse)")
    w = pd.DataFrame({"item": as_text(wh["item"]), "on_hand": to_number(as_text(wh["on_hand"]))})
    key = ["item"]
    if "city" in wh.columns:
        w["city"] = as_text(wh["city"])
        key = ["city", "item"]
    if (d := w.duplicated(key)).any():
        r = w[d].iloc[0]
        raise ValueError(f"warehouse file lists {r['item']!r} more than once{' for ' + r['city'] if 'city' in w else ''}")
    bad = ~(w["on_hand"] >= 0)
    if bad.any():
        warn.append(f"{int(bad.sum())} warehouse rows have blank, unreadable or negative stock; nothing is sent from them: "
                    + ", ".join(w["item"][bad].head(3)))
    w = w[~bad].reset_index(drop=True)
    row = pd.MultiIndex.from_frame(w[key]) if len(key) > 1 else pd.Index(w["item"])
    src = row.get_indexer(pd.MultiIndex.from_frame(ids[key]) if len(key) > 1 else pd.Index(ids["item"]))
    if (src < 0).all():
        raise ValueError("no item in the warehouse file matches the sales file; check the item names" + (" and cities" if len(key) > 1 else ""))
    if (src < 0).any():
        gone = ids[src < 0].drop_duplicates(key)
        warn.append(f"{len(gone)} SKUs that stores sell have no usable row in the warehouse file; nothing planned for them: "
                    + ", ".join(gone["item"].head(3)))
    return src, w["on_hand"].to_numpy(float), w


def read_limits(limits: pd.DataFrame | None, stores: pd.Index, warn: list[str]) -> np.ndarray | None:
    if limits is None:
        return None
    if {"store", "max_units"} - set(limits.columns):
        raise ValueError("store limits file needs the columns store, max_units")
    m = pd.Series(to_number(as_text(limits["max_units"])).to_numpy(), index=as_text(limits["store"]))
    if m.index.duplicated().any() or not (m >= 0).all():
        raise ValueError("store limits file has a store twice, or a max_units that is blank, negative or not a number")
    if len(lost := m.index.difference(stores)):
        warn.append(f"{len(lost)} stores in the limits file are not in the sales file: {', '.join(lost[:3])}")
    if len(free := stores.difference(m.index)):
        warn.append(f"{len(free)} stores have no limit in the limits file; none used")
    return m.reindex(stores).fillna(np.inf).to_numpy(float)


# ------------------------------------------------------------------------ the plan
def plan(panel: data.Panel, stock: pd.DataFrame, warehouse: pd.DataFrame, s: Settings | None = None,
         products: pd.DataFrame | None = None, limits: pd.DataFrame | None = None, missing_is_zero: bool = False) -> dict:
    """The truck list, what each SKU is short of, and what was assumed."""
    s = s or Settings()
    warn = list(panel.warnings)
    demand = _known(panel, len(panel.dates))
    if not panel.stock_known:
        warn.append("the sales file has no oos_hours, so demand is what sold: a store that was empty looks slower than it is")
    ids = pd.DataFrame({"item": panel.keys["product"].astype(str), "location": panel.keys["store"].astype(str),
                        "city": panel.keys["city"].astype(str)})
    if ids.duplicated(["item", "location"]).any():
        raise ValueError("a store appears under two cities or categories for the same SKU; give each store its own name")
    if len(ids) and (panel.keys["store"].astype(str) == ids["city"]).all():
        raise ValueError("the sales file has cities but no stores; this plan needs one row per date, store and product")
    if "on_order" not in stock.columns:
        stock = stock.assign(on_order=0)
        warn.append("the store stock file has no on_order column; units already on a truck are not counted and may be sent twice")
    if "location" not in stock.columns:
        raise ValueError("the store stock file needs a location column with the store name")
    st, w = orders.check_stock(stock, ids, missing_is_zero)
    warn += [x.replace("not ordered", "nothing planned").replace("add it with --open-orders or it will be ordered twice",
                                                                 "add it to on_order or it will be sent twice")
             .replace("a purchase order is already out", "a truck is already on its way") for x in w]
    ids["level"] = orders.daily_level(demand)
    ids["source"], avail, wh = check_warehouse(warehouse, ids, warn)
    df = ids.merge(st, on=["item", "location"], how="inner")
    if (gone := int(df["level"].isna().sum())):
        warn.append(f"{gone} store-SKUs with stock were not listed in the last {orders.LEVEL_DAYS} days; nothing planned")
    df = df[df["level"].notna() & (df["source"] >= 0)].reset_index(drop=True)
    if df.empty:
        raise ValueError("no store-SKU has sales, store stock and warehouse stock; check that the names match across the files")
    keep = None if products is None else products[[c for c in ("product", "case_pack", "shelf_life_days") if c in products]]
    sett, notes = orders._settings(df[["item", "location"]], keep, 1)
    warn += notes
    pack, life = sett["case_pack"].to_numpy(), sett["shelf_life_days"].to_numpy()
    cover = learn_cover(demand, s)
    f = df["level"].to_numpy(float)
    have = (df["on_hand"] + df["on_order"]).to_numpy(float)
    most = f * np.floor(life * (1 - orders.MIN_SHELF_LIFE_LEFT)) if np.isfinite(life).any() else np.full(len(f), np.inf)
    most = np.where(np.isfinite(life), most, np.inf)
    need = np.maximum(np.minimum(f * cover, most) - have, 0)
    want = np.ceil(need / pack - 1e-9) * pack
    fits = np.where(np.isfinite(most), np.floor(np.maximum(np.where(np.isfinite(most), most, 0) - have, 0) / pack + 1e-9) * pack, np.inf)
    held = (need > 0) & (fits < pack)
    want = np.maximum(np.minimum(want, fits), 0)
    if held.any():
        warn.append(f"{int(held.sum())} store-SKUs need stock but one case would outlast the shelf life; not sent: "
                    + ", ".join(f"{a} at {b}" for a, b in df.loc[held, ["item", "location"]].head(3).to_numpy()))
    stores = pd.Index(sorted(df["location"].unique()))
    store = stores.get_indexer(df["location"])
    limit = read_limits(limits, stores, warn)
    src = df["source"].to_numpy()
    send = share_out(f, have, want, pack, src, avail, store, limit)
    n = np.maximum(f, 1e-9)
    df["daily_demand"], df["case_pack"], df["wanted"], df["send"] = f, pack, want, send
    df["short"] = want - send
    df["days_before"], df["days_after"] = have / n, (have + send) / n
    left = avail - np.bincount(src, weights=send, minlength=len(avail))
    dry = left[src] < pack
    df["held_back_by"] = np.where(df["short"] <= 0, "", np.where(dry, "warehouse", "truck limit"))
    df["because"] = [(f"{r.on_hand:,.0f} on hand" + (f" + {r.on_order:,.0f} on the way" if r.on_order else "")
                      + f" = {r.days_before:.1f} days at {r.daily_demand:,.1f} a day; aim {cover:.1f} days, gets to {r.days_after:.1f}"
                      + (f"; {r.short:,.0f} fewer than wanted ({r.held_back_by})" if r.short > 0 else ""))
                     for r in df.itertuples()]
    df = df.drop(columns="source").rename(columns={"location": "store"})
    df = df.sort_values(["store", "days_before", "send"], ascending=[True, True, False]).reset_index(drop=True)
    g = df.assign(city=df["city"] if "city" in wh else "all").groupby(["city", "item"], sort=False)
    sku = g.agg(wanted=("wanted", "sum"), sent=("send", "sum"), short=("short", "sum"), stores_short=("short", lambda x: int((x > 0).sum())),
                lowest_days=("days_after", "min")).reset_index()
    wkey = wh.assign(city=wh["city"] if "city" in wh else "all")[["city", "item", "on_hand"]].rename(columns={"on_hand": "warehouse"})
    sku = sku.merge(wkey, on=["city", "item"]).sort_values("short", ascending=False, kind="stable").reset_index(drop=True)
    return {"lines": df, "skus": sku, "cover_days": cover, "warnings": warn, "settings": s,
            "cover_from": "your setting" if s.cover_days is not None else f"your own last trucks, to serve {s.fill_rate:.0%} of units"}


# ------------------------------------------------------------------------ replay
RULES = {"plan": "this plan: next case to the store that runs out first",
         "cut": "same days of cover, every store cut by the same percentage",
         "yesterday": "replace what each store sold yesterday",
         "share": "split the warehouse by share of last week's sales",
         "biggest": "fill the biggest stores first, to the same days of cover"}


def _by_priority(want: np.ndarray, priority: np.ndarray, source: np.ndarray, avail: np.ndarray) -> np.ndarray:
    o = np.lexsort((-priority, source))
    w, src = want[o], source[o]
    start = np.flatnonzero(np.r_[True, src[1:] != src[:-1]])
    before = np.cumsum(w) - w
    before = before - np.repeat(before[start], np.diff(np.r_[start, len(src)]))
    out = np.zeros(len(want))
    out[o] = np.clip(avail[src] - before, 0, w)
    return out


def _scaled(want: np.ndarray, source: np.ndarray, avail: np.ndarray) -> np.ndarray:
    """Everybody gets the same share of what they want; whole units, the odd ones by largest remainder."""
    total = np.bincount(source, weights=want, minlength=len(avail))
    q = want * np.minimum(avail / np.maximum(total, 1e-9), 1)[source]
    whole = np.floor(q + 1e-9)
    odd = np.minimum(avail, np.round(np.bincount(source, weights=q, minlength=len(avail)))) - np.bincount(source, weights=whole, minlength=len(avail))
    return whole + _by_priority((q - whole > 1e-9) * 1.0, q - whole, source, odd)


def replay(p: data.Panel, actual: np.ndarray, s: Settings | None = None, days: int = 7, by_city: bool = False,
           supply: tuple[float, ...] = SUPPLY, end: int | None = None, demand_is: str | None = None) -> dict:
    """Send trucks over `days` past days under each rule and count units served. Loose units, no truck limits.

    actual: the demand to serve, one row per series. Past stock counts are not in a sales file, so every rule starts
    each store at the same days of cover, and before each truck the warehouse gets `supply` x the demand of the last
    14 days. Each decision sees only the days before it. Unserved demand is lost.
    """
    s = s or Settings()
    T = end or len(p.dates)
    first = T - days
    if first < 21 + s.horizon:
        raise ValueError(f"the replay needs at least {21 + s.horizon + days} days of sales, found {T}")
    key = ["city", "product"] if by_city else ["product"]
    src = p.keys.groupby(key, sort=False).ngroup().to_numpy()
    n, m = p.n, int(src.max()) + 1
    y = np.nan_to_num(actual)
    info = {}
    for t in range(first, T, s.every):
        d = _known(p, t)
        info[t] = (np.nan_to_num(orders.daily_level(d)), learn_cover(d, s), np.nan_to_num(orders.daily_level(p.sales[:, :t], 7)),
                   np.nan_to_num(p.sales[:, max(0, t - s.every):t]).sum(1))
    out = {}
    for share in supply:
        out[share] = {}
        for rule in RULES:
            lvl, cover, _, _ = info[first]
            have = np.round(lvl * cover)
            wh = np.zeros(m)
            road = np.zeros((n, days + s.arrives_in))
            served = total = stock = 0.0
            for i in range(days):
                t = first + i
                if t in info:
                    lvl, cover, week, last = info[t]
                    wh = wh + np.round(share * s.every * np.bincount(src, weights=lvl, minlength=m))
                    pos = have + road.sum(1)
                    want = np.maximum(np.ceil(lvl * cover - pos - 1e-9), 0)
                    if rule == "plan":
                        q = share_out(lvl, pos, want, np.ones(n), src, wh)
                    elif rule == "biggest":
                        q = _by_priority(want, lvl, src, wh)
                    elif rule == "cut":
                        q = _scaled(want, src, wh)
                    elif rule == "yesterday":
                        q = _scaled(np.ceil(last - 1e-9), src, wh)
                    else:
                        q = _scaled(week * (wh / np.maximum(np.bincount(src, weights=week, minlength=m), 1e-9))[src], src, wh)
                    wh = wh - np.bincount(src, weights=q, minlength=m)
                    road[:, i + s.arrives_in - 1] += q
                have = have + road[:, i]
                road[:, i] = 0
                sold = np.minimum(have, y[:, t])
                have = have - sold
                served += sold.sum()
                total += y[:, t].sum()
                stock += have.sum()
            out[share][rule] = {"served": round(float(served / max(total, 1e-9)), 4), "left_days": round(float(stock / max(total, 1e-9)), 2)}
    return {"window": [str(p.dates[first].date()), str(p.dates[T - 1].date())], "days": days, "results": out,
            "cover_days": info[first][1], "demand": demand_is or ("sales plus estimated lost sales" if p.stock_known else "sales as recorded")}


def verdict(r: dict) -> dict:
    """Which rules beat the plan outright (more units served from no more stock, or as many from less), and which tie?"""
    beat, tie = [], []
    for share, rows in r["results"].items():
        a = rows["plan"]
        for k, v in rows.items():
            if k != "plan" and v["served"] >= a["served"] and v["left_days"] <= a["left_days"]:
                (tie if v == a else beat).append(f"{RULES[k]} (warehouse at {share:.0%})")
    return {"beaten_by": beat, "ties_with": tie}


def replay_markdown(r: dict) -> str:
    L = [f"# Would the plan have worked? {r['window'][0]} to {r['window'][1]}", "",
         f"Demand served: {r['demand']}. Past stock counts are not in a sales file, so every rule starts from the same stock and the same "
         "warehouse deliveries.", "", "| warehouse gets, share of demand | rule | units served | left in stores, days of demand |", "|---:|---|---:|---:|"]
    L += [f"| {share:.0%} | {RULES[k]} | {v['served']:.1%} | {v['left_days']:.2f} |" for share, rows in r["results"].items() for k, v in rows.items()]
    v = verdict(r)
    L += ["", "**A simpler rule did better here:** " + "; ".join(v["beaten_by"]) + "." if v["beaten_by"] else
          "No other rule served as many units from as little stock." if not v["ties_with"] else
          "No other rule did better. The same result: " + "; ".join(v["ties_with"]) + "."]
    return "\n".join(L)


# ------------------------------------------------------------------------ one page
def finish(r: dict, source: str, test: dict | None = None, top: int = 15) -> dict:
    s, lines, sku = r["settings"], r["lines"], r["skus"]
    go = lines[lines["send"] > 0]
    short = sku[sku["short"] > 0]
    shown = lines.round(3)
    out = {"units": float(go["send"].sum()), "lines": int(len(go)), "stores": int(go["store"].nunique()),
           "units_short": float(sku["short"].sum()), "skus_short": int(len(short)), "cover_days": r["cover_days"],
           "warnings": r["warnings"],
           "short": short.head(50).round(2).to_dict("records"),
           "trucks": go.groupby("store").agg(lines=("send", "size"), units=("send", "sum"), short=("short", "sum")).reset_index().to_dict("records"),
           "first_lines": go.sort_values(["days_before", "daily_demand"], ascending=[True, False], kind="stable").head(50)[["store", "item", "send", "because"]].to_dict("records"),
           "receipts": {"source": source, "cover_days_from": r["cover_from"], "formulas": {
               "days_of_stock": f"(on_hand + on_order) / mean demand of the last {orders.LEVEL_DAYS} days, stockout hours added back when known",
               "wanted": "daily demand x cover_days - (on_hand + on_order), up to whole cases, never past 70% of shelf life",
               "send": "the next case goes to the store with the fewest days of stock of that SKU, until the warehouse or the truck is out",
               "must_last": f"{s.horizon} day(s): until the truck after this one lands"}}}
    out["files"] = [str(workspace.save(shown[shown["send"] > 0].drop(columns="because"), "store_refill.csv")),
                    str(workspace.save(shown, "store_refill_all.csv")), str(workspace.save(sku.round(3), "warehouse_short.csv"))]
    L = ["# Warehouse to store refill plan", "",
         f"- **Send:** {out['units']:,.0f} units in {out['lines']:,} lines to {out['stores']} stores.",
         f"- **Short:** {out['units_short']:,.0f} units across {out['skus_short']} SKUs could not be filled.",
         f"- Each store is filled to {r['cover_days']:.1f} days of stock ({r['cover_from']}).", ""]
    if r["warnings"]:
        L += ["**Check before you load:**", ""] + [f"- {w}" for w in r["warnings"]] + [""]
    if len(short):
        L += [f"## 1. SKUs that ran short (top {min(top, len(short))} of {len(short)})", "",
              "| SKU | warehouse | stores want | sent | short | stores short | lowest store ends at |", "|---|---:|---:|---:|---:|---:|---:|"]
        L += [f"| {x.item}{'' if x.city == 'all' else ' (' + x.city + ')'} | {x.warehouse:,.0f} | {x.wanted:,.0f} | {x.sent:,.0f} | {x.short:,.0f} | {x.stores_short} | {x.lowest_days:.1f} days |"
              for x in short.head(top).itertuples()] + [""]
    L += [f"## 2. Trucks (top {min(top, len(out['trucks']))} of {len(out['trucks'])}, biggest first)", "", "| store | lines | units | short |", "|---|---:|---:|---:|"]
    L += [f"| {x['store']} | {x['lines']} | {x['units']:,.0f} | {x['short']:,.0f} |" for x in sorted(out["trucks"], key=lambda x: -x["units"])[:top]]
    L += ["", f"## 3. Emptiest shelves first (top {min(top, len(go))} of {len(go):,} lines)", "", "| store | SKU | send | because |", "|---|---|---:|---|"]
    L += [f"| {x['store']} | {x['item']} | {x['send']:,.0f} | {x['because']} |" for x in out["first_lines"][:top]]
    L += ["", f"All lines: {out['files'][0]}", "", "It does not know shelf space, festivals or planned promotions. Check those before you load."]
    md = "\n".join(L)
    if test:
        out["replay"] = {**test, "verdict": verdict(test)}
        md += "\n\n" + replay_markdown(test)
    out["report_markdown"] = md
    path = workspace.path("store_refill.md")
    path.write_text(md)
    out["files"].append(str(path))
    return out


def build(sales: str, stock: str, warehouse: str, s: Settings | None = None, products: str | None = None, limits: str | None = None,
          missing_stock_is_zero: bool = False, test: bool = False) -> dict:
    p = data.load_csv(sales)
    read = lambda f: pd.read_csv(f, dtype=str, keep_default_na=False).rename(columns=lambda c: c.strip().lower())
    w = read(warehouse)
    r = plan(p, read(stock), w, s, read_products(products) if products else None, read(limits) if limits else None, missing_stock_is_zero)
    return finish(r, str(sales).split("/")[-1], replay(p, _known(p, len(p.dates)), s, by_city="city" in w) if test else None)


def demo(s: Settings | None = None, seed: int = 11) -> dict:
    """Fictional dark stores and one warehouse that is short of some SKUs, replayed against hidden true demand."""
    p, truth = data.synthetic(seed=seed)
    rng = np.random.default_rng(seed)
    lvl = np.nan_to_num(orders.daily_level(_known(p, len(p.dates))))
    k = p.keys
    stock = pd.DataFrame({"item": k["product"], "location": k["store"], "on_hand": np.round(lvl * rng.uniform(0, 1.8, p.n)), "on_order": 0})
    need = pd.Series(lvl).groupby(k["product"].to_numpy()).sum()
    wh = pd.DataFrame({"item": need.index, "on_hand": np.round(need.to_numpy() * rng.uniform(0.3, 3, len(need)))})
    prods = pd.DataFrame({"product": need.index, "case_pack": rng.choice([1, 6], len(need))})
    return finish(plan(p, stock, wh, s, prods), "synthetic snack brand (fictional)",
                  replay(p, truth, s, demand_is="the made-up brand's hidden true demand"))
