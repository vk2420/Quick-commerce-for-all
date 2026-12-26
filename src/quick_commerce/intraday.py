"""The midday refill check: what will run out by tonight, and how much to send.

For people who run dark stores and can still move stock today. At a chosen hour
(noon by default) it looks at every store x SKU pair:

1. ``rest_of_day``   forecast for the rest of today = this morning's forecast,
                     corrected by how the morning sold against it.
2. ``fit_risk``      chance that a pair on the shelf now is empty before closing,
                     learned from this site's own last days (logistic regression).
3. ``check``         two lists: empty now, and most likely to run out; each with
                     the shelf level that covers the rest of the day.

``backtest`` replays past days with only what was known at that hour, and
compares the list with rules a manager could use without any tool.
Everything is deterministic. An assistant may explain these numbers, never make one.
"""

from __future__ import annotations

import warnings
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from . import engine, workspace
from .data import FRN_RENAME, KEYS, SELLING_HOURS, Panel, hour_profiles
from .importer import to_dates, to_number

CLOSE = SELLING_HOURS.stop            # 22: the last selling hour ends here
FEATURES = ["afternoons it ran out (recent days count more)", "afternoon hours it was empty (recent days count more)",
            "ran out yesterday afternoon", "morning sales against forecast", "share of the store already empty"]
FADE = 0.8                              # weight of a day against the day after it, in the two "recent" features
RANK_POWER = 3                          # list order = chance ^ 3 x units still to sell; picked on a tuning week


@dataclass
class Hours:
    """Hourly history. A pair-day that is not listed has NaN units in every hour."""
    keys: pd.DataFrame                  # one row per pair: city, store, product, category
    dates: pd.DatetimeIndex
    units: np.ndarray                   # (pairs, days, 24) units sold
    oos: np.ndarray                     # (pairs, days, 24) True = out of stock in that hour
    discount: np.ndarray                # (pairs, days)
    holiday: np.ndarray                 # (days,)
    on_hand: np.ndarray | None = None   # (pairs, days, 24) units left at the end of the hour, if known
    source: str = ""
    notes: list[str] = field(default_factory=list)
    last_hour: int | None = None        # last hour with a row on the last day, when read from a file

    @property
    def listed(self) -> np.ndarray:
        return ~np.isnan(self.units[:, :, 0])


@dataclass
class Settings:
    at: int = 12                        # the check runs at this hour and sees the hours before it
    arrives_in: int = 2                 # hours until a refill sent now is on the shelf
    train_days: int = 14                # past days the risk model learns from
    list_share: float = 0.05            # length of the list, as a share of pairs on the shelf
    service: float = 0.8                # cover: the shelf level lasts to closing this often

    def __post_init__(self):
        if not SELLING_HOURS.start < self.at < CLOSE:
            raise ValueError(f"the check hour must be between {SELLING_HOURS.start + 1} and {CLOSE - 1}")
        if self.arrives_in < 0 or self.at + self.arrives_in >= CLOSE:
            raise ValueError(f"a refill sent at {self.at}:00 must arrive before closing at {CLOSE}:00")
        if not 0 < self.list_share <= 1 or not 0.5 <= self.service < 1:
            raise ValueError("list share must be above 0 and at most 1, and cover at least 0.5 and below 1")


# ------------------------------------------------------------------ preparation
def daily_panel(h: Hours, known_days: int) -> tuple[Panel, np.ndarray]:
    """The daily panel, with hour profiles learned from the first known_days days only."""
    n, T = h.listed.shape
    ls = h.listed
    row = np.repeat(np.arange(n), known_days)[ls[:, :known_days].ravel()]
    u = h.units[:, :known_days].reshape(-1, 24)[ls[:, :known_days].ravel()]
    o = h.oos[:, :known_days].reshape(-1, 24)[ls[:, :known_days].ravel()]
    # minlength: a pair first listed later still needs a (pooled) profile
    prof = hour_profiles(np.vstack([u, np.zeros((1, 24))]), np.vstack([o, np.ones((1, 24), bool)]),
                         np.append(row, n - 1))
    share = np.where(ls, np.einsum("ijk,ik->ij", (~h.oos).astype(np.float32), prof), np.nan)
    sales = np.where(ls, np.nan_to_num(h.units).sum(2), np.nan)
    p = Panel(h.keys, h.dates, sales.astype(float), share, h.oos[:, :, SELLING_HOURS].sum(2).astype(float),
              h.discount, h.holiday, np.zeros((n, T)), True, h.source, list(h.notes))
    return p, prof


def _recover(p: Panel) -> np.ndarray:
    with warnings.catch_warnings():                                 # pairs with no days yet: empty means, handled
        warnings.simplefilter("ignore", RuntimeWarning)
        return engine.recover_demand(p)


def _day(h: Hours, p: Panel, prof: np.ndarray, t: int, s: Settings) -> dict:
    """Everything known about day t at hour s.at. Reads days before t and the hours before s.at of day t."""
    q = engine.head(p, t)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        f = engine.fit_forecast(q, _recover(q), 14)
    day = engine.predict(f, p.dates[t:t + 1], p.discount[:, t:t + 1], p.holiday[t:t + 1])[:, 0]
    am = h.units[:, t, :s.at]
    empty_am = h.oos[:, t, :s.at]
    sold = np.nan_to_num(am).sum(1)
    expected = day * ((~empty_am) * prof[:, :s.at]).sum(1)          # only the hours it was on the shelf
    a28 = slice(max(0, t - 28), t)
    pm = h.oos[:, a28, s.at:CLOSE] & h.listed[:, a28, None]
    w = FADE ** np.arange(pm.shape[1])[::-1]
    left = h.on_hand[:, t, s.at - 1] if h.on_hand is not None else None
    live = h.listed[:, t]
    empty = live & (h.oos[:, t, s.at - 1] if left is None else left <= 0)
    store = pd.factorize(h.keys["store"])[0]
    in_store = np.maximum(np.bincount(store, weights=live), 1)
    return {"live": live, "now_empty": empty, "on_shelf": live & ~empty, "day": day, "sold": sold,
            "expected": expected, "rest_share": prof[:, s.at:CLOSE].sum(1),
            "late_share": prof[:, s.at + s.arrives_in:CLOSE].sum(1), "on_hand": left,
            "out7": pm[:, -7:].any(2).sum(1), "yday": pm[:, -1].any(1),
            "out_days": pm.any(2) @ w / w.sum(), "out_hours": pm.mean(2) @ w / w.sum(),
            "store_empty": (np.bincount(store, weights=empty) / in_store)[store]}


def _outcome(h: Hours, p: Panel, dem: np.ndarray, prof: np.ndarray, t: int, s: Settings) -> dict:
    """What happened after the check. dem = recovered demand on the days known when this is asked."""
    share = np.nan_to_num(p.in_stock_share[:, t], nan=1.0)
    sales = np.nan_to_num(p.sales[:, t])
    d = np.nan_to_num(dem[:, t])
    full = np.where(share < engine.CLEAN, (d - sales) / np.maximum(1 - share, 1e-9), d)
    empty = h.oos[:, t] * prof
    rest_sales = np.nan_to_num(h.units[:, t, s.at:CLOSE]).sum(1)
    return {"ran_out": h.oos[:, t, s.at:CLOSE].any(1), "rest_sales": rest_sales,
            "rest_demand": rest_sales + empty[:, s.at:CLOSE].sum(1) * full,
            "lost_late": empty[:, s.at + s.arrives_in:CLOSE].sum(1) * full}


# ------------------------------------------------------------- 1. rest of the day
def rest_of_day(d: dict, k: float) -> np.ndarray:
    """Forecast for the rest of the day x (sold + k) / (expected + k). A large k trusts the forecast more."""
    return d["day"] * d["rest_share"] * pace(d, k)


def pace(d: dict, k: float) -> np.ndarray:
    return (d["sold"] + k) / (d["expected"] + k)


def fit_pace(past: list[tuple[dict, dict]]) -> float:
    """Pick k on past days, in multiples of a typical morning, by the error it leaves on the rest of the day."""
    unit = float(np.mean(np.concatenate([d["expected"][d["live"]] for d, _ in past])))
    grid = [unit * m for m in (0.25, 0.5, 1, 2, 4, 8, 1e6)]
    err = [sum(np.abs(rest_of_day(d, k) - o["rest_demand"])[d["on_shelf"]].sum() for d, o in past) for k in grid]
    return grid[int(np.argmin(err))]


def fit_shelf(past: list[tuple[dict, dict]], k: float, service: float, bins: int = 10) -> tuple[np.ndarray, np.ndarray]:
    """Shelf level = forecast x factor. The factor is the `service` quantile of demand / forecast on past days, by
    forecast size, because slow sellers vary more."""
    f = np.concatenate([rest_of_day(d, k)[d["live"]] for d, _ in past])
    y = np.concatenate([o["rest_demand"][d["live"]] for d, o in past])
    ok = f > 0
    f, y = f[ok], y[ok]
    if len(f) == 0:
        return np.array([]), np.array([1.0])
    edges = np.unique(np.quantile(f, np.linspace(0, 1, bins + 1)[1:-1]))
    b = np.searchsorted(edges, f)
    r = y / f
    pooled = np.quantile(r, service)
    fac = np.array([np.quantile(r[b == i], service) if (b == i).sum() >= 30 else pooled for i in range(len(edges) + 1)])
    return edges, np.maximum(fac, 1.0)


# ----------------------------------------------------------- 2. chance of running out
def _features(d: dict, k: float) -> np.ndarray:
    c = [d["out_days"], d["out_hours"], d["yday"], np.log(np.clip(pace(d, k), 0.1, 10)), d["store_empty"]]
    if d["on_hand"] is not None:                                    # stock left against what is still to sell
        c.append(np.log(np.clip((np.maximum(d["on_hand"], 0) + 0.5) / (rest_of_day(d, k) + 0.5), 0.02, 50)))
    return np.column_stack(c).astype(float)


def _logit_fit(X: np.ndarray, y: np.ndarray, ridge: float = 1.0, steps: int = 25) -> dict:
    mu, sd = X.mean(0), X.std(0)
    sd = np.where(sd > 1e-9, sd, 1.0)
    Z = np.column_stack([np.ones(len(X)), (X - mu) / sd])
    pen = np.full(Z.shape[1], ridge)
    pen[0] = 1e-6
    b = np.zeros(Z.shape[1])
    b[0] = np.log((y.sum() + 1) / (len(y) - y.sum() + 1))
    for _ in range(steps):
        pr = 1 / (1 + np.exp(-np.clip(Z @ b, -30, 30)))
        g = Z.T @ (y - pr) - pen * b
        H = (Z * (pr * (1 - pr))[:, None]).T @ Z + np.diag(pen)
        step = np.linalg.solve(H, g)
        b = b + step
        if np.abs(step).max() < 1e-8:
            break
    return {"mu": mu, "sd": sd, "b": b}


def _logit(m: dict, X: np.ndarray) -> np.ndarray:
    return 1 / (1 + np.exp(-np.clip(m["b"][0] + ((X - m["mu"]) / m["sd"]) @ m["b"][1:], -30, 30)))


def fit_risk(past: list[tuple[dict, dict]], s: Settings) -> dict:
    k = fit_pace(past)
    X = np.vstack([_features(d, k)[d["on_shelf"]] for d, _ in past])
    y = np.concatenate([o["ran_out"][d["on_shelf"]] for d, o in past]).astype(float)
    return {"k": k, "logit": _logit_fit(X, y), "shelf": fit_shelf(past, k, s.service), "rows": int(len(y)), "days": len(past)}


def score(d: dict, m: dict) -> dict:
    """Chance of running out, the units still to sell, the rank and the shelf level to refill to."""
    p = _logit(m["logit"], _features(d, m["k"]))
    rest = rest_of_day(d, m["k"])
    late = d["day"] * d["late_share"] * pace(d, m["k"])             # what a refill sent now can still serve
    edges, fac = m["shelf"]
    level = rest * fac[np.searchsorted(edges, rest)]
    # A pair that is empty now cannot sell before the refill lands, so it needs less.
    level = np.where(d["now_empty"], level * late / np.maximum(rest, 1e-9), level)
    return {"p_out": p, "rest": rest, "late": late, "rank": p ** RANK_POWER * late, "shelf_level": level}


def _past(h: Hours, p: Panel, prof: np.ndarray, t: int, s: Settings, cache: dict) -> list[tuple[dict, dict]]:
    start = max(14, t - s.train_days)
    if t - start < 7:
        raise ValueError(f"need at least 21 full days of hourly history before the day of the check, found {t}")
    dem = _recover(engine.head(p, t))
    out = []
    for d in range(start, t):
        if d not in cache:
            cache[d] = _day(h, p, prof, d, s)
        out.append((cache[d], _outcome(h, p, dem, prof, d, s)))
    return out


def _top(x: np.ndarray, m: np.ndarray, k: int) -> np.ndarray:
    return np.argsort(-np.where(m, x, -np.inf), kind="stable")[:k]


# -------------------------------------------------------------------- backtest
def backtest(h: Hours, s: Settings | None = None, days: int = 7, end: int | None = None) -> dict:
    """Replay the check on `days` past days ending at day `end`, each with only what was known at that hour.

    Rules a manager could use, at the same list length and among the same pairs (on the shelf at the check):
    - fastest sellers this morning
    - ran out yesterday afternoon, fastest this morning first
    - afternoons out in the last 7 days x units sold this morning
    - last night's stockout risk list (engine.stockout_risk), which knows nothing of today
    """
    s = s or Settings()
    T = end or len(h.dates)
    first = T - days
    p, prof = daily_panel(h, first)
    p = engine.head(p, T)
    dem_all = _recover(p)
    cache: dict = {}
    lists = {k: [] for k in ("midday_check", "fastest_this_morning", "out_yesterday_then_fastest", "out_most_this_week_x_morning", "last_nights_risk_list")}
    base, fc, shelf_hit, empties, brier = [], [], [], [], []
    for t in range(first, T):
        past = _past(h, p, prof, t, s, cache)
        m = fit_risk(past, s)
        d = _day(h, p, prof, t, s)
        cache[t] = d
        o = _outcome(h, p, dem_all, prof, t, s)
        r = score(d, m)
        on = d["on_shelf"]
        n = max(1, int(np.ceil(s.list_share * on.sum())))
        night = engine.stockout_risk(engine.head(p, t), list_share=1.0)["score"]
        nightly = np.full(len(on), -1.0)
        nightly[night.index.to_numpy()] = night.to_numpy()
        picks = {"midday_check": _top(r["rank"], on, n), "fastest_this_morning": _top(d["sold"], on, n),
                 "out_yesterday_then_fastest": _top(d["yday"] * 1e9 + d["sold"], on, n),
                 "out_most_this_week_x_morning": _top(d["out7"] * d["sold"], on, n),
                 "last_nights_risk_list": _top(nightly, on, n)}
        tot = max(o["lost_late"][on].sum(), 1e-9)
        for name, ix in picks.items():
            lists[name].append((o["ran_out"][ix].mean(), o["lost_late"][ix].sum() / tot))
        base.append(o["ran_out"][on].mean())
        brier.append((r["p_out"][on].mean(), ((r["p_out"] - o["ran_out"])[on] ** 2).mean()))
        stay = on & ~o["ran_out"]
        plain = d["day"] * d["rest_share"]
        fc.append([np.abs(f - y)[w].sum() for f in (plain, r["rest"]) for y, w in ((o["rest_demand"], on), (o["rest_sales"], stay))]
                  + [o["rest_demand"][on].sum(), o["rest_sales"][stay].sum()])
        shelf_hit.append((o["rest_demand"] <= r["shelf_level"] + 1e-9)[on].mean())
        e = d["now_empty"]
        empties.append((e.sum() / max(d["live"].sum(), 1), h.oos[e, t, s.at + s.arrives_in:CLOSE].all(1).mean() if e.any() else np.nan,
                        o["lost_late"][e].sum() / max(o["lost_late"][d["live"]].sum(), 1e-9)))
    fc = np.array(fc).sum(0)
    out = {"window": [str(p.dates[first].date()), str(p.dates[T - 1].date())], "days": days, "check_hour": s.at,
           "refill_arrives": s.at + s.arrives_in, "list_share": s.list_share,
           "ran_out_any_pair_on_shelf": round(float(np.mean(base)), 4),
           "lists": {k: {"ran_out_by_close": round(float(np.mean([a for a, _ in v])), 4),
                         "lost_units_on_list": round(float(np.mean([b for _, b in v])), 4)} for k, v in lists.items()},
           "by_day": {k: [[round(float(a), 4), round(float(c), 4)] for a, c in v] for k, v in lists.items()},
           "mean_chance_given": round(float(np.mean([a for a, _ in brier])), 4),
           "brier": round(float(np.mean([b for _, b in brier])), 4),
           "rest_of_day_wape": {
               "all_on_shelf_recovered_demand": {"morning_ignored": round(float(fc[0] / fc[4]), 4), "morning_used": round(float(fc[2] / fc[4]), 4)},
               "stayed_in_stock_actual_sales": {"morning_ignored": round(float(fc[1] / fc[5]), 4), "morning_used": round(float(fc[3] / fc[5]), 4)}},
           "shelf_level_covered_the_day": round(float(np.mean(shelf_hit)), 4), "shelf_level_target": s.service,
           "empty_at_check": {"share_of_pairs": round(float(np.mean([a for a, _, _ in empties])), 4),
                              "still_empty_all_evening": round(float(np.nanmean([b for _, b, _ in empties])), 4),
                              "share_of_late_lost_units": round(float(np.mean([c for _, _, c in empties])), 4)},
           "protocol": "refitted each day on the days before it; that day's hours are used only up to the check"}
    return out


# ----------------------------------------------------------- FreshRetailNet-50K
def load_freshretailnet_hours(*paths: str) -> Hours:
    """FreshRetailNet-50K parquet files (train, then eval), kept by the hour. Sales are scaled, and it has no stock counts."""
    df = pd.concat([pd.read_parquet(q) for q in paths], ignore_index=True).rename(columns=FRN_RENAME)
    df["date"] = pd.to_datetime(df["date"])
    keys = df[KEYS].drop_duplicates().sort_values(KEYS).reset_index(drop=True)
    i = pd.MultiIndex.from_frame(keys).get_indexer(pd.MultiIndex.from_frame(df[KEYS]))
    dates = pd.DatetimeIndex(sorted(df["date"].unique()))
    j = dates.get_indexer(df["date"])
    shape = (len(keys), len(dates))
    units, oos = np.full((*shape, 24), np.nan, np.float32), np.zeros((*shape, 24), bool)
    units[i, j], oos[i, j] = np.stack(df["hours_sale"].to_numpy()), np.stack(df["hours_stock_status"].to_numpy()).astype(bool)
    disc = np.ones(shape)
    disc[i, j] = df["discount"]
    hol = df.groupby("date")["holiday"].max().reindex(dates).to_numpy(float)
    return Hours(keys, dates, units, oos, disc, hol, None, "FreshRetailNet-50K")


# ------------------------------------------------------------------ own export
HOURLY_ALIASES = {"sku": "product", "item": "product", "dark_store": "store", "location": "store", "qty": "units",
                  "quantity": "units", "sales_units": "units", "day": "date", "stock": "on_hand", "stock_left": "on_hand", "oos": "out_of_stock"}


def load_hourly_csv(path: str, date_order: str | None = None) -> Hours:
    """An hourly export, the last date being today: date, hour (0-23), store, product, units, and either
    on_hand (units left at the end of the hour) or out_of_stock (1 if empty in that hour). Optional: city,
    category, discount (price paid / list price), holiday.

    Hours with no row count as no sales, and keep the stock last seen for that pair.
    Dates that could be day first or month first are refused unless date_order ('dmy' or 'mdy') says which.
    """
    df = pd.read_csv(path, dtype=str)
    df.columns = [c.strip().lower() for c in df.columns]
    df = df.rename(columns={c: HOURLY_ALIASES[c] for c in df.columns if c in HOURLY_ALIASES})
    need = {"date", "hour", "store", "product", "units"} - set(df.columns)
    if need:
        raise ValueError(f"{path}: missing column(s) {sorted(need)}; need date, hour, store, product, units")
    stock_col = "on_hand" if "on_hand" in df else "out_of_stock" if "out_of_stock" in df else None
    if stock_col is None:
        raise ValueError(f"{path}: needs on_hand (units left at the end of the hour) or out_of_stock (0/1). Without it, "
                         "an empty shelf looks the same as a slow hour")
    for c in ("city", "category"):
        if c not in df:
            df[c] = "all"
    for c in KEYS:
        df[c] = df[c].fillna("").str.strip()
    if (df[["store", "product"]] == "").any().any():
        raise ValueError(f"{path}: every row needs a store and a product")
    days = pd.Series(df["date"].unique())
    df["date"] = df["date"].map(dict(zip(days, to_dates(days, date_order)[0])))
    df["hour"] = pd.to_numeric(df["hour"], errors="coerce")
    if df["date"].isna().any() or not (df["hour"].between(0, 23) & (df["hour"] % 1 == 0)).all():
        raise ValueError(f"{path}: every row needs a date (not in the future) and a whole hour from 0 to 23")
    keys = df[KEYS].drop_duplicates()
    if keys.duplicated(["store", "product"]).any():
        raise ValueError(f"{path}: a store and product pair appears under two cities or categories")
    keys = keys.sort_values(KEYS).reset_index(drop=True)
    notes = []
    df["units"], df[stock_col] = to_number(df["units"]), to_number(df[stock_col])
    for bad, what in ((df["units"].isna(), "blank or unreadable units; they count as no sales"),
                      (df["units"] < 0, "negative units (returns?); they count as no sales"),
                      (df[stock_col].isna(), f"blank or unreadable {stock_col}; they keep the stock last seen"),
                      (df.duplicated(["date", "hour", "store", "product"]), "a repeated date, hour, store and product; their units are added up")):
        if bad.any():
            notes.append(f"{int(bad.sum())} rows have {what}")
    df["units"] = df["units"].fillna(0).clip(lower=0)
    i = pd.MultiIndex.from_frame(keys).get_indexer(pd.MultiIndex.from_frame(df[KEYS]))
    dates = pd.DatetimeIndex(sorted(df["date"].unique()))
    j, hr = dates.get_indexer(df["date"]), df["hour"].to_numpy(int)
    n, T = len(keys), len(dates)
    units = np.zeros((n, T, 24))
    np.add.at(units, (i, j, hr), df["units"].to_numpy(float))
    stock = np.full((n, T, 24), np.nan)
    ok = df[stock_col].notna().to_numpy()
    stock[i[ok], j[ok], hr[ok]] = df.loc[ok, stock_col]
    stock = pd.DataFrame(stock.reshape(n, -1)).ffill(axis=1).to_numpy().reshape(n, T, 24)
    # On sale from the first day to the last day seen; still on sale today if seen in the last 7 days.
    seen = np.zeros((n, T), bool)
    seen[i, j] = True
    first, last = seen.argmax(1), T - 1 - seen[:, ::-1].argmax(1)
    last = np.where(last >= T - 8, T - 1, last)
    day = np.arange(T)[None, :]
    listed = (day >= first[:, None]) & (day <= last[:, None])
    unknown = listed[:, :, None] & np.isnan(stock)
    if unknown[:, :, SELLING_HOURS].any():
        notes.append(f"{int(unknown[:, :, SELLING_HOURS].any(2).sum())} pair-days have hours with no stock figure yet; they count as in stock")
    quiet = int((listed[:, -1] & ~seen[:, -1]).sum())
    if quiet:
        notes.append(f"{quiet} pairs have no row today; they count as on sale with no sales and the stock last seen")
    if stock_col == "on_hand":
        oos = (np.nan_to_num(stock, nan=1.0) <= 0) & (units == 0)
        on_hand = stock
    else:
        oos, on_hand = np.nan_to_num(stock) > 0, None
        notes.append("no on_hand column: the check gives the shelf level to refill to, not the units to send")
    units[~listed] = np.nan
    oos[~listed] = False
    disc = np.ones((n, T))
    if "discount" in df:
        d = to_number(df["discount"]).fillna(1.0)
        g = d.groupby([i, j]).mean()
        disc[g.index.get_level_values(0), g.index.get_level_values(1)] = g.to_numpy()
    hol = np.zeros(T)
    if "holiday" in df:
        hol = to_number(df["holiday"]).fillna(0).groupby(df["date"]).max().reindex(dates).to_numpy(float)
    return Hours(keys, dates, units, oos, disc, hol, on_hand, str(path).split("/")[-1], notes,
                 int(df.loc[df["date"] == dates[-1], "hour"].max()))


# ------------------------------------------------------------------ today's check
def check(h: Hours, s: Settings | None = None) -> dict:
    """The refill check for the last day in the data. Hours at or after s.at of that day are never read."""
    s = s or Settings()
    t = len(h.dates) - 1
    if h.last_hour is not None and h.last_hour < s.at - 1:
        raise ValueError(f"the file stops at {h.last_hour}:59 on {h.dates[t].date()}; a check at {s.at}:00 needs sales up to "
                         f"{s.at - 1}:59. Export again, or use --at {h.last_hour + 1}")
    p, prof = daily_panel(h, t)
    m = fit_risk(_past(h, p, prof, t, s, {}), s)
    d = _day(h, p, prof, t, s)
    r = score(d, m)
    df = h.keys.copy()
    df["sold_so_far"] = d["sold"]
    df["expected_so_far"] = d["expected"]
    df["still_to_sell"] = np.where(d["now_empty"], r["late"], r["rest"])
    df["chance_out_by_close"] = np.where(d["now_empty"], 1.0, r["p_out"])
    df["afternoons_out_last7"] = d["out7"]
    df["ran_out_yesterday"] = d["yday"]
    df["refill_to"] = np.ceil(r["shelf_level"] - 1e-9)
    if d["on_hand"] is not None:
        df["on_hand"] = d["on_hand"]
        df["send"] = np.maximum(df["refill_to"] - df["on_hand"].clip(lower=0), 0)
    on = d["on_shelf"]
    n = int(np.ceil(s.list_share * on.sum()))
    risk = df.iloc[_top(r["rank"], on, n)]
    empty = df[d["now_empty"]].sort_values("still_to_sell", ascending=False, kind="stable")
    known = "send" in df
    arrive = s.at + s.arrives_in

    def ask(x) -> str:
        if not known:
            return f"refill to {x.refill_to:,.0f}"
        if not np.isfinite(x.on_hand):
            return f"count the shelf, then refill to {x.refill_to:,.0f}"
        return f"send {x.send:,.0f}" if x.send > 0 else "enough on the shelf"

    def row(x, why: str) -> dict:
        return {"store": x.store, "product": x.product, "do": ask(x), "because": why,
                "chance_out_by_close": round(float(x.chance_out_by_close), 3), "still_to_sell": round(float(x.still_to_sell), 1),
                "refill_to": float(x.refill_to),
                **({"on_hand": float(x.on_hand), "send": float(x.send)} if known and np.isfinite(x.on_hand) else {})}

    risk_rows = [row(x, (f"sold {x.sold_so_far:,.1f} by {s.at}:00 against {x.expected_so_far:,.1f} expected; ran out on "
                         f"{x.afternoons_out_last7} of the last 7 afternoons{', including yesterday' if x.ran_out_yesterday else ''}"
                         + (f"; {x.on_hand:,.0f} left" if known and np.isfinite(x.on_hand) else "")
                         + f"; about {x.still_to_sell:,.1f} still to sell by {CLOSE}:00"))
                 for x in risk.itertuples()]
    empty_rows = [row(x, (f"empty at {s.at}:00 after selling {x.sold_so_far:,.1f}; about {x.still_to_sell:,.1f} would still sell "
                          f"between {arrive}:00 and {CLOSE}:00")) for x in empty.itertuples()]
    out = {"date": str(h.dates[t].date()), "check_hour": s.at, "refill_arrives": arrive, "pairs": int(d["live"].sum()),
           "empty_now_count": len(empty_rows), "at_risk_count": len(risk_rows),
           "empty_now": empty_rows, "at_risk": risk_rows, "warnings": list(h.notes),
           "receipts": {"source": h.source, "history": [str(h.dates[0].date()), str(h.dates[t - 1].date())],
                        "hours_used_today": f"0:00 to {s.at - 1}:59", "learned_from": f"{m['rows']:,} pair-days over the last {m['days']} days",
                        "formulas": formulas(s, known)}}
    listing = pd.concat([empty.assign(list="empty now"), risk.assign(list="at risk")]).round(3)
    out["files"] = [str(workspace.save(listing, "refill_list.csv"))]
    return out


def formulas(s: Settings, stock_known: bool = False) -> dict:
    return {"still_to_sell": "this morning's forecast x share of the day left x (sold + k) / (expected + k); expected counts only the "
                             "hours it was on the shelf; k is picked on past days",
            "chance_out_by_close": "logistic regression on past days: " + "; ".join(FEATURES)
                                   + ("; stock left against still to sell" if stock_known else ""),
            "at_risk": f"on the shelf at {s.at}:00, top {s.list_share:.0%} by chance ^ {RANK_POWER} x units still to sell after the refill lands",
            "refill_to": f"still to sell x the factor that covered {s.service:.0%} of past days, by forecast size",
            "send": "refill_to - on_hand, rounded up, never below 0"}


def markdown(c: dict, top: int = 20) -> str:
    L = [f"# Refill check, {c['date']} at {c['check_hour']}:00", "",
         f"- **Empty now:** {len(c['empty_now'])} of {c['pairs']} store-SKU pairs.",
         f"- **Likely to run out by {CLOSE}:00:** the {len(c['at_risk'])} pairs worth a refill first. It has to land by {c['refill_arrives']}:00.", ""]
    if c["warnings"]:
        L += ["**Check before you act:**", ""] + [f"- {w}" for w in c["warnings"]] + [""]
    for title, key in (("1. Empty now", "empty_now"), ("2. Likely to run out tonight", "at_risk")):
        rows = c[key]
        L += [f"## {title} (top {min(top, len(rows))} of {len(rows)})", ""]
        if not rows:
            L += ["None.", ""]
            continue
        L += ["| store | SKU | do | chance it runs out | because |", "|---|---|---|---:|---|"]
        L += [f"| {x['store']} | {x['product']} | {x['do']} | {'empty' if key == 'empty_now' else format(x['chance_out_by_close'], '.0%')} | {x['because']} |"
              for x in rows[:top]]
        L.append("")
    L += [f"Full list: {', '.join(c['files'])}", "",
          "The amounts do not know shelf space, pack sizes or what the warehouse has. Check those before you send."]
    return "\n".join(L)


LABELS = {"midday_check": "this check", "fastest_this_morning": "fastest sellers this morning",
          "out_yesterday_then_fastest": "ran out yesterday afternoon, fastest first",
          "out_most_this_week_x_morning": "afternoons out this week x sold this morning",
          "last_nights_risk_list": "last night's risk list"}


def verdict(b: dict) -> dict:
    """Does the check beat every simple rule on this data, on both measures?"""
    ours = b["lists"]["midday_check"]
    lose = []
    for k, v in b["lists"].items():
        behind = [word for m, word in (("ran_out_by_close", "how often it was right"), ("lost_units_on_list", "lost units caught"))
                  if v[m] >= ours[m]]
        if k != "midday_check" and behind:
            lose.append(f"{LABELS[k]} (as good or better on {' and '.join(behind)})")
    return {"beats_every_simple_rule": not lose, "not_beaten_on_both": lose}


def backtest_markdown(b: dict) -> str:
    v = verdict(b)
    L = [f"# Would the {b['check_hour']}:00 check have worked? {b['window'][0]} to {b['window'][1]}", "",
         f"Each day used only what was known at {b['check_hour']}:00. Every list has the same length.", "",
         "| list | ran out by close | units lost after the refill would land, caught by the list |", "|---|---:|---:|"]
    L += [f"| {LABELS[k]} | {x['ran_out_by_close']:.1%} | {x['lost_units_on_list']:.1%} |" for k, x in b["lists"].items()]
    L += [f"| any pair on the shelf | {b['ran_out_any_pair_on_shelf']:.1%} | {b['list_share']:.0%} |", "",
          "The check beat every simple rule on both measures." if v["beats_every_simple_rule"] else
          "**The check did not beat every simple rule here.** Still in the running: " + "; ".join(v["not_beaten_on_both"]) + ".", "",
          f"The shelf level covered the rest of the day for {b['shelf_level_covered_the_day']:.0%} of pairs (target {b['shelf_level_target']:.0%})."]
    return "\n".join(L)


# ------------------------------------------------------------------- fictional data
def synthetic_hours(stores: int = 12, products: int = 40, days: int = 50, seed: int = 11) -> tuple[Hours, np.ndarray]:
    """Fictional dark stores with hidden hourly demand and stock counts. Returns what an owner sees, and the demand.

    Each day has its own level and each hour its own chance, so the morning hints at the evening but does not
    give it away. Stock is filled each morning to a level that is too low for some pairs.
    """
    rng = np.random.default_rng(seed)
    S, P = [a.ravel() for a in np.meshgrid(np.arange(stores), np.arange(products), indexing="ij")]
    n = len(S)
    dates = pd.date_range("2026-01-05", periods=days, freq="D")
    dow = np.array([0.95, 0.9, 0.92, 0.97, 1.08, 1.2, 1.15])[dates.day_of_week.to_numpy()]
    hr = np.arange(24)
    prof = np.exp(-0.5 * ((hr - 18.5) / 2.6) ** 2) + 0.7 * np.exp(-0.5 * ((hr - 9) / 2) ** 2)
    prof[:SELLING_HOURS.start] = prof[CLOSE:] = 0
    prof = prof / prof.sum()
    mu = (rng.lognormal(2.2, 0.8, products)[P] * rng.lognormal(0, 0.3, stores)[S])[:, None] * dow[None, :]
    mu = mu * rng.gamma(8.0, 1 / 8.0, (n, days))
    demand = rng.poisson(mu[:, :, None] * prof).astype(float)
    fill = np.ceil(mu.mean(1) * rng.uniform(0.8, 1.9, n))[:, None] * np.ones(days)
    left = np.maximum(fill[:, :, None] - demand.cumsum(2), 0)
    units = -np.diff(np.concatenate([fill[:, :, None], left], axis=2), axis=2)
    oos = (left <= 0) & (units == 0)
    keys = pd.DataFrame({"city": "Northgate", "store": [f"DS-{s:03d}" for s in S], "product": [f"SNK-{p:03d}" for p in P],
                         "category": [f"cat-{p % 4}" for p in P]})
    return Hours(keys, dates, units, oos, np.ones((n, days)), np.zeros(days), left, "synthetic dark stores (fictional)",
                 ["Fictional data."]), demand


def amount_test(h: Hours, demand: np.ndarray, s: Settings | None = None, days: int = 7) -> dict:
    """Only possible with hidden demand: play the refill amounts forward and count units saved and left over.

    All rules refill the same pairs (this check's list and the empty ones), so only the amounts differ.
    """
    s = s or Settings()
    T = len(h.dates)
    p, prof = daily_panel(h, T - days)
    go = s.at + s.arrives_in
    covers = sorted({0.6, 0.7, 0.8, 0.9, s.service})
    simple = ("no refill", "send this morning's sales again", "fill to the usual rest of day (mean of 7 days)")
    names = simple + tuple(f"this check, {c:.0%} cover" for c in covers)
    tot = {k: np.zeros(4) for k in names}
    cache: dict = {}
    for t in range(T - days, T):
        d = _day(h, p, prof, t, s)
        past = _past(h, p, prof, t, s, cache)
        m = fit_risk(past, s)
        r = score(d, m)
        on = d["on_shelf"]
        ix = np.concatenate([np.flatnonzero(d["now_empty"]), _top(r["rank"], on, int(np.ceil(s.list_share * on.sum())))])
        have = d["on_hand"][ix]
        usual = np.nan_to_num(h.units[ix, t - 7:t, s.at:CLOSE]).sum(2).mean(1)
        sends = dict(zip(simple, (0 * have, d["sold"][ix], np.maximum(np.ceil(usual) - have, 0))))
        for c, name in zip(covers, names[len(simple):]):
            level = score(d, {**m, "shelf": fit_shelf(past, m["k"], c)})["shelf_level"][ix]
            sends[name] = np.maximum(np.ceil(level - 1e-9) - have, 0)
        before, after = demand[ix, t, s.at:go].sum(1), demand[ix, t, go:CLOSE].sum(1)
        for k, q in sends.items():
            shelf = np.maximum(have - before, 0) + q
            tot[k] += [q.sum(), np.maximum(after - shelf, 0).sum(), np.maximum(shelf - after, 0).sum(), after.sum()]
    return {k: {"units_sent": round(float(v[0])), "units_lost_after_refill": round(float(v[1])),
                "left_at_close": round(float(v[2])), "demand_after_refill": round(float(v[3]))} for k, v in tot.items()}


def demo(s: Settings | None = None, seed: int = 11) -> dict:
    """A fictional chain checked at noon on its last day, with the replay and the amount test."""
    s = s or Settings()
    h, demand = synthetic_hours(seed=seed)
    b = backtest(h, s)
    return finish(check(h, s), {**b, "verdict": verdict(b), "amounts": amount_test(h, demand, s)})


def build(path: str, s: Settings | None = None, test: bool = False, date_order: str | None = None) -> dict:
    s = s or Settings()
    h = load_hourly_csv(path, date_order)
    out = check(h, s)
    if not test:
        return finish(out)
    past = len(h.dates) - 1                                          # today is not over, so it cannot be scored
    b = backtest(h, s, days=min(7, past - 21), end=past) if past >= 22 else None
    if b is None:
        raise ValueError(f"the replay needs at least 22 full days before today, found {past}")
    return finish(out, {**b, "verdict": verdict(b)})


def finish(out: dict, b: dict | None = None) -> dict:
    md = markdown(out)
    if b:
        out["backtest"] = b
        md += "\n\n" + backtest_markdown(b)
        if "amounts" in b:
            md += ("\n\n## Refill amounts, on the hidden demand of the fictional stores\n\n| amount rule, same pairs | units sent | "
                   "lost after the refill | left at close |\n|---|---:|---:|---:|\n")
            md += "\n".join(f"| {k} | {v['units_sent']:,} | {v['units_lost_after_refill']:,} | {v['left_at_close']:,} |"
                            for k, v in b["amounts"].items())
            md += ("\n\nCover is a choice: more cover loses fewer sales and leaves more on the shelf. For the same leftovers, sending "
                   "this morning's sales again does about as well. The gain is in knowing which pairs to refill.")
    out["report_markdown"] = md
    path = workspace.path("refill.md")
    path.write_text(md)
    out["files"].append(str(path))
    return out
