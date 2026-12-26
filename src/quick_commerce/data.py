"""Quick commerce data: one panel of SKU x dark store x day, with stock hours if known.

Three ways in:

- ``load_freshretailnet``: the open FreshRetailNet-50K dataset (898 front
  warehouses, 18 cities, 863 fresh SKUs, 90 days, hourly sales and hourly
  stock status, CC BY 4.0). Download the parquet files yourself; no data is
  shipped with this repository.
- ``load_csv``: a founder's own export, cleaned and reported on by ``importer``.
- ``synthetic``: a fictional brand with hidden true demand, so every number
  the pack produces can be graded against the truth (``qcom demo``).

Everything downstream works on ``Panel``. ``in_stock_share`` is the part of a
normal day's demand that falls in hours when the SKU was on the shelf: 1.0 is
a full day in stock, 0.6 means hours that usually carry 40% of the day's
demand were out of stock. When only daily data exists it is 1.0 unless an
``oos_hours`` column says otherwise.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

KEYS = ["city", "store", "product", "category"]
MIN_DAYS = 14                         # two of every weekday: less says nothing about demand
SELLING_HOURS = slice(6, 22)          # hours 6:00 to 21:59 count for availability


@dataclass
class Panel:
    keys: pd.DataFrame                  # one row per series: city, store, product, category
    dates: pd.DatetimeIndex
    sales: np.ndarray                   # (series, days) units sold (censored by stockouts)
    in_stock_share: np.ndarray          # (series, days) share of normal demand in in-stock hours
    oos_selling_hours: np.ndarray       # (series, days) hours out of stock within selling hours
    discount: np.ndarray                # (series, days) price paid / list price, 1.0 = no discount
    holiday: np.ndarray                 # (days,) 0/1
    activity: np.ndarray                # (series, days) 0/1 promotion or campaign flag
    hourly: bool = False                # True if in_stock_share came from hourly stock status
    source: str = ""
    notes: list[str] = field(default_factory=list)
    extras: dict = field(default_factory=dict)  # e.g. clean hourly days kept for the masking test
    warnings: list[str] = field(default_factory=list)   # what the user should check in their file
    stock_known: bool = True            # False: no out-of-stock hours, so lost sales cannot be measured

    @property
    def n(self) -> int:
        return len(self.keys)

    def subset(self, idx: np.ndarray) -> "Panel":
        return Panel(self.keys.iloc[idx].reset_index(drop=True), self.dates, self.sales[idx],
                     self.in_stock_share[idx], self.oos_selling_hours[idx], self.discount[idx],
                     self.holiday, self.activity[idx], self.hourly, self.source, list(self.notes))


# ------------------------------------------------------------- hourly profiles
def hour_profiles(hourly_sales: np.ndarray, oos: np.ndarray, group: np.ndarray, k: float = 10.0) -> np.ndarray:
    """Share of daily demand per hour, per series, from fully in-stock days only.

    hourly_sales, oos: (rows, 24) with one row per series-day; group: (rows,) the
    series index. A series' own profile is shrunk toward the pooled profile of
    all series by n / (n + k), n = its fully in-stock days with sales, so a
    series with few clean days borrows the shape of the rest.
    """
    full = (oos[:, SELLING_HOURS].sum(1) == 0) & (hourly_sales.sum(1) > 0)
    n_series = int(group.max()) + 1
    sums = np.zeros((n_series, 24))
    np.add.at(sums, group[full], hourly_sales[full])
    counts = np.bincount(group[full], minlength=n_series).astype(float)
    pooled = hourly_sales[full].sum(0)
    pooled = pooled / max(pooled.sum(), 1e-12)
    own = sums / np.maximum(sums.sum(1, keepdims=True), 1e-12)
    w = (counts / (counts + k))[:, None]
    prof = w * own + (1 - w) * pooled
    return prof / prof.sum(1, keepdims=True)


def _pivot(df: pd.DataFrame, col: str, sid: np.ndarray, did: np.ndarray, shape, fill) -> np.ndarray:
    out = np.full(shape, fill, dtype=float)
    out[sid, did] = df[col].to_numpy(float)
    return out


def _assemble(df: pd.DataFrame, source: str, share: np.ndarray | None, oos_h: np.ndarray | None,
              hourly: bool, notes: list[str], every_day: bool = False) -> Panel:
    keys = df[KEYS].drop_duplicates().sort_values(KEYS).reset_index(drop=True)
    sid = pd.MultiIndex.from_frame(df[KEYS]).map(
        {k: i for i, k in enumerate(pd.MultiIndex.from_frame(keys))}).to_numpy()
    dates = pd.DatetimeIndex(sorted(pd.to_datetime(df["date"]).unique()))
    if every_day:                       # a day missing from the whole file is unknown, not skipped
        dates = pd.date_range(dates[0], dates[-1], freq="D")
    did = dates.get_indexer(pd.to_datetime(df["date"]))
    shape = (len(keys), len(dates))
    sales = _pivot(df, "units", sid, did, shape, np.nan)
    sh = np.full(shape, 1.0)
    oh = np.zeros(shape)
    if share is not None:
        sh[sid, did] = share
    if oos_h is not None:
        oh[sid, did] = oos_h
    missing = np.isnan(sales)
    if missing.any():
        notes.append(f"{int(missing.sum())} series-days missing from the file were treated as not listed")
    sh[missing] = np.nan
    disc = _pivot(df, "discount", sid, did, shape, 1.0) if "discount" in df else np.ones(shape)
    act = _pivot(df, "activity", sid, did, shape, 0.0) if "activity" in df else np.zeros(shape)
    hol = np.zeros(len(dates))
    if "holiday" in df:
        h = df.groupby(pd.to_datetime(df["date"]))["holiday"].max()
        hol = h.reindex(dates).fillna(0).to_numpy(float)
    return Panel(keys, dates, sales, sh, oh, disc, hol, act, hourly, source, notes)


# ----------------------------------------------------------- FreshRetailNet-50K
FRN_RENAME = {"city_id": "city", "store_id": "store", "product_id": "product",
              "first_category_id": "category", "dt": "date", "sale_amount": "units",
              "holiday_flag": "holiday", "activity_flag": "activity"}


def load_freshretailnet(*paths: str, sample_series: int | None = None, seed: int = 0) -> Panel:
    """Load FreshRetailNet-50K parquet files (train, and eval if given) into one panel.

    sample_series keeps a random subset of store x product series, for speed.
    Note: the dataset's sale_amount is a scaled quantity, not raw units or money.
    """
    try:
        df = pd.concat([pd.read_parquet(p) for p in paths], ignore_index=True)
    except ImportError as e:  # pragma: no cover - depends on the user's install
        raise ImportError("reading parquet needs pyarrow: uv pip install 'quick-commerce-agents[parquet]'") from e
    df = df.rename(columns=FRN_RENAME)
    if sample_series:
        s = df[["store", "product"]].drop_duplicates().sample(
            n=min(sample_series, len(df[["store", "product"]].drop_duplicates())), random_state=seed)
        df = df.merge(s, on=["store", "product"])
    df = df.sort_values(KEYS + ["date"]).reset_index(drop=True)
    hs = np.stack(df["hours_sale"].to_numpy()).astype(np.float32)
    st = np.stack(df["hours_stock_status"].to_numpy()).astype(bool)      # 1 = out of stock
    series = df.groupby(KEYS, sort=False).ngroup().to_numpy()
    prof = hour_profiles(hs, st, series)
    share = ((~st) * prof[series]).sum(1)
    oos_h = st[:, SELLING_HOURS].sum(1)
    notes = ["FreshRetailNet-50K (CC BY 4.0, Dingdong). sale_amount is scaled, so units are relative, not pieces.",
             "Hourly stock status is used: in_stock_share = demand share of the hours the SKU was on the shelf."]
    keep = [c for c in KEYS + ["date", "units", "discount", "holiday", "activity"] if c in df]
    panel = _assemble(df[keep], "FreshRetailNet-50K", share, oos_h, True, notes)
    # Keep fully in-stock days from the last 28 days of the first file, with their hourly
    # sales: the masking test hides their evening hours and checks the recovered demand.
    first_end = pd.read_parquet(paths[0], columns=["dt"])["dt"].max()
    d = pd.to_datetime(df["date"])
    clean = ((oos_h == 0) & (hs.sum(1) > 0) & (d > pd.Timestamp(first_end) - pd.Timedelta(days=28))
             & (d <= pd.Timestamp(first_end))).to_numpy()
    rows = np.flatnonzero(clean)
    if len(rows) > 20000:
        rows = np.random.default_rng(seed).choice(rows, 20000, replace=False)
    sid = pd.MultiIndex.from_frame(df.loc[rows, KEYS]).map(
        {k: i for i, k in enumerate(pd.MultiIndex.from_frame(panel.keys))}).to_numpy()
    panel.extras["clean_hours"] = {"series": sid, "day": panel.dates.get_indexer(d.iloc[rows]),
                                   "hourly": hs[rows].astype(float), "profile": prof[series[rows]]}
    return panel


# ------------------------------------------------------------------ own export
def load_csv(path: str, **options) -> Panel:
    """A daily export (date, store or city, product, units; optional category, oos_hours, discount,
    holiday, activity) or an app export the importer recognises. Options go to importer.load.

    What was repaired, guessed or left out is in Panel.notes and Panel.warnings.
    """
    from . import importer
    got = importer.load([path], kind="sales", **options)
    return from_sales(got.sales, path.split("/")[-1], got.notes, got.warnings)


def from_sales(df: pd.DataFrame, source: str, notes: list[str], warnings: list[str]) -> Panel:
    """Clean daily sales (importer.load) as a panel. Days without any row stay unknown."""
    share = oos = None
    notes = list(notes)
    if "oos_hours" in df:
        oos = df["oos_hours"].to_numpy(float)
        share = 1 - oos / 16.0          # no hourly profile: assume demand spread evenly over 16 selling hours
        oos = np.nan_to_num(oos)
        notes.append("oos_hours given without hourly sales: lost demand assumes an even spread over 16 selling hours")
    df = df.assign(**{c: df[c].astype(str) for c in KEYS})
    panel = _assemble(df, source, share, oos, False, notes, every_day=True)
    if len(panel.dates) < MIN_DAYS:
        raise ValueError(f"{source}: {len(panel.dates)} days of sales; at least {MIN_DAYS} are needed")
    panel.warnings = list(warnings)
    panel.stock_known = share is not None and bool(np.isfinite(share).any())
    return panel


# ------------------------------------------------------------------- synthetic
def synthetic(stores: int = 30, products: int = 40, days: int = 84, seed: int = 11) -> tuple[Panel, np.ndarray]:
    """A fictional snack brand across dark stores in four fictional cities.

    Returns the panel (what a founder would see: censored sales and stock hours)
    and the hidden true demand (series, days) used to grade the agents.
    Stock is refilled each morning to a target that is sometimes too low, so
    fast SKUs run out in the evening peak, as they do in real dark stores.
    """
    rng = np.random.default_rng(seed)
    cities = np.array(["Northgate", "Riverton", "Eastvale", "Lakeside"])
    store_city = rng.integers(0, len(cities), stores)
    store_size = rng.lognormal(0, 0.35, stores)
    cat = rng.integers(0, 5, products)
    base = rng.lognormal(0.6, 0.9, products)                              # long tail of SKUs
    trend = rng.normal(0, 0.004, products)
    elastic = rng.uniform(1.0, 2.5, 5)                                     # by category
    dow = np.array([0.95, 0.9, 0.92, 0.97, 1.08, 1.2, 1.15])
    prof = np.exp(-0.5 * ((np.arange(24) - 19) / 2.6) ** 2) + 0.6 * np.exp(-0.5 * ((np.arange(24) - 9) / 2) ** 2)
    prof[:6] = prof[:6] * 0.05
    prof = prof / prof.sum()
    dates = pd.date_range("2026-01-05", periods=days, freq="D")
    holiday = np.isin(np.arange(days), [20, 21, 55, 70]).astype(float)
    S, P = np.meshgrid(np.arange(stores), np.arange(products), indexing="ij")
    S, P = S.ravel(), P.ravel()
    listed = rng.random(len(S)) < np.clip(0.55 + 0.25 * np.log1p(base[P]), 0.3, 1.0)
    S, P = S[listed], P[listed]
    n = len(S)
    disc = np.where(rng.random((n, days)) < 0.12, rng.choice([0.8, 0.85, 0.9], (n, days)), 1.0)
    act = (disc < 1).astype(float)
    t = np.arange(days)
    mu = (base[P][:, None] * store_size[S][:, None] * np.exp(trend[P][:, None] * t)
          * dow[dates.day_of_week.to_numpy()][None, :] * disc ** (-elastic[cat[P]][:, None])
          * (1 + 0.3 * holiday)[None, :])
    true = rng.gamma(4.0, mu / 4.0)                                        # over-dispersed daily demand
    hourly = true[:, :, None] * prof[None, None, :]
    target = mu * rng.uniform(0.75, 1.6, (n, 1))                           # some SKUs chronically under-stocked
    cum = np.cumsum(hourly, axis=2)
    oos = cum - hourly >= target[:, :, None]                               # shelf empty once target is sold
    sold = np.minimum(true, target)
    share = ((~oos) * prof[None, None, :]).sum(2)
    oos_h = oos[:, :, SELLING_HOURS].sum(2)
    keys = pd.DataFrame({"city": cities[store_city[S]], "store": [f"DS-{s:03d}" for s in S],
                         "product": [f"SNK-{p:03d}" for p in P], "category": [f"cat-{c}" for c in cat[P]]})
    order = keys.sort_values(KEYS).index.to_numpy()
    panel = Panel(keys.iloc[order].reset_index(drop=True), dates, np.round(sold[order], 2), share[order],
                  oos_h[order].astype(float), disc[order], holiday, act[order], True,
                  "synthetic snack brand (fictional)", ["Synthetic data with hidden true demand."])
    return panel, true[order]
