"""Turn a messy export into clean daily sales or stock, and say what was changed.

Two promises. Nothing is altered in silence: every dropped row, repaired value and guess ends up in
``notes`` (what was done) or ``warnings`` (what you should check). And nothing unknown becomes zero: a
value that cannot be read stays unknown.

``PRESETS`` holds the column names of app exports as seen in public code that reads them. They are not
official documentation and the apps change them, so a preset is a head start, not a guarantee. Any other
file works with the plain column names, or with a mapping file (``qcom import --template``).
"""

from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

SELLING_HOURS = 16
MAX_UNREADABLE = 0.2          # more than this share of rows unreadable: refuse the file
SALES_COLUMNS = ["date", "city", "store", "product", "category", "units"]
EXTRAS = ["oos_hours", "discount", "holiday", "activity"]

# target column -> accepted headers, best first. Headers are compared in lower case with _ for punctuation.
PLAIN_SALES = {
    "date": ["date", "day", "order_date", "ordered_date", "dt"],
    "store": ["store", "dark_store", "store_id", "store_name", "location"],
    "city": ["city", "city_name"],
    "product": ["product", "sku", "item", "sku_name", "item_name", "product_name"],
    "category": ["category", "sku_category"],
    "units": ["units", "qty", "quantity", "sales_units", "units_sold", "qty_sold"],
    "oos_hours": ["oos_hours", "out_of_stock_hours"], "discount": ["discount"],
    "holiday": ["holiday"], "activity": ["activity"],
}
PLAIN_STOCK = {
    "date": ["date", "snapshot_date"], "item": ["item", "product", "sku", "item_name", "sku_name"],
    "location": ["location", "city", "store", "warehouse"],
    "on_hand": ["on_hand", "stock", "stock_on_hand", "qty_on_hand"],
    "on_order": ["on_order", "open_po_qty", "open_orders"],
}
PRESETS = {
    ("Blinkit", "sales"): {
        "signature": ["item_id", "city_name", "qty_sold"],
        "columns": {"date": ["date"], "city": ["city_name"], "id": ["item_id"], "name": ["item_name"],
                    "category": ["category"], "units": ["qty_sold"]}},
    ("Zepto", "sales"): {
        "signature": ["sku_number", "sku_name", "city"], "dates": "dmy",
        "columns": {"date": ["date"], "city": ["city"], "id": ["ean", "sku_number"], "name": ["sku_name"],
                    "category": ["sku_category"], "units": ["sales_qty_units", "units"]}},
    ("Instamart", "sales"): {
        "signature": ["ordered_date", "item_code", "units_sold"],
        "columns": {"date": ["ordered_date"], "city": ["city"], "store": ["store_id"], "id": ["item_code"],
                    "name": ["product_name"], "category": ["l1_category"], "units": ["units_sold"]}},
    ("Blinkit", "stock"): {
        "signature": ["item_id", "backend_inv_qty"],
        "columns": {"date": ["date", "created_at"], "city": ["city_name"], "id": ["item_id"], "name": ["item_name"],
                    "on_hand": ["backend_inv_qty"], "on_hand_2": ["frontend_inv_qty"]}},
    ("Instamart", "stock"): {
        "signature": ["skucode", "warehouseqtyavailable"],
        "columns": {"city": ["city"], "id": ["skucode"], "name": ["skudescription"],
                    "on_hand": ["warehouseqtyavailable"], "on_order": ["openpoquantity"]}},
}
CITY_NAMES = {"bangalore": "Bengaluru", "gurgaon": "Gurugram", "bombay": "Mumbai", "calcutta": "Kolkata",
              "madras": "Chennai", "mysore": "Mysuru"}

TEMPLATE = {
    "app": "MyApp", "kind": "sales", "dates": "dmy",
    "columns": {"date": "Order Date", "city": "City", "store": "Store Id (leave out if the export has none)",
                "id": "SKU Code", "name": "SKU Name", "category": "Category", "units": "Units Sold"},
}


@dataclass
class Imported:
    sales: pd.DataFrame | None = None
    stock: pd.DataFrame | None = None
    notes: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    dropped: int = 0


# ------------------------------------------------------------------ reading cells
_GROUPED = re.compile(r"\d{1,3}(?:,\d{2,3})*,\d{3}(?:\.\d+)?")


def to_number(s: pd.Series) -> pd.Series:
    """Numbers as people export them: "1,234", "1,23,456", "₹ 45.50", "(5)" for minus 5. Unreadable -> NaN."""
    if pd.api.types.is_numeric_dtype(s):
        return s.astype(float).where(np.isfinite(s.astype(float)))

    def one(v: object) -> float:
        t = re.sub(r"^(?:₹|rs\.?|inr)\s*", "", str(v).strip(), flags=re.I)
        neg = t.startswith("(") and t.endswith(")")
        t = t.strip("()").strip()
        if t.startswith("-"):
            neg, t = True, t[1:].strip()
        if _GROUPED.fullmatch(t):
            t = t.replace(",", "")
        if not re.fullmatch(r"\d+(?:\.\d*)?(?:[eE][+-]?\d+)?|\.\d+", t):
            return np.nan
        return -float(t) if neg else float(t)

    values = {v: one(v) for v in s.unique()}
    return s.map(values).astype(float)


def to_dates(s: pd.Series, order: str | None = None) -> tuple[pd.Series, str]:
    """(dates, how they were read). Day and month are never guessed: if every date could be read both
    ways and `order` ('dmy' or 'mdy') is not given, the file is refused."""
    t = s.astype(str).str.strip()
    out = pd.Series(pd.NaT, index=s.index, dtype="datetime64[ns]")
    ymd = t.str.extract(r"^(\d{4})[-/.]?(\d{2}|\d(?=[-/.]))[-/.]?(\d{1,2})(?:[T ].*)?$")
    num = t.str.extract(r"^(\d{1,2})[-/.](\d{1,2})[-/.](\d{4}|\d{2})(?:[T ,].*)?$")
    named = t.str.extract(r"^(\d{1,2})[-/ ]([A-Za-z]{3,9})[-/ ,]+(\d{4}|\d{2})$")

    def build(y: pd.Series, m: pd.Series, d: pd.Series) -> pd.Series:
        y = pd.to_numeric(y)
        parts = pd.DataFrame({"year": y.where(y >= 100, y + 2000), "month": pd.to_numeric(m), "day": pd.to_numeric(d)})
        return pd.to_datetime(parts, errors="coerce").astype("datetime64[ns]")

    how = "year first"
    k = ymd[0].notna()
    out[k] = build(ymd.loc[k, 0], ymd.loc[k, 1], ymd.loc[k, 2])
    k = num[0].notna()
    if k.any():
        a, b = pd.to_numeric(num.loc[k, 0]), pd.to_numeric(num.loc[k, 1])
        if order is None:
            if (a > 12).any() and (b > 12).any():
                raise ValueError("dates mix day-first and month-first; fix the file or pass --dates dmy or mdy")
            if not (a > 12).any() and not (b > 12).any():
                raise ValueError(f"dates like {t[k].iloc[0]!r} can be read day-first or month-first; pass --dates dmy or mdy")
            order = "dmy" if (a > 12).any() else "mdy"
        dmy = order == "dmy"
        out[k] = build(num.loc[k, 2], num.loc[k, 1 if dmy else 0], num.loc[k, 0 if dmy else 1])
        how = "day first" if dmy else "month first"
    k = named[0].notna()
    if k.any():
        months = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
        out[k] = build(named.loc[k, 2], named.loc[k, 1].str[:3].str.lower().map(months), named.loc[k, 0])
        how = "day, month name, year" if not num[0].notna().any() else how
    latest = pd.Timestamp.now().normalize() + pd.Timedelta(days=1)
    return out.where((out >= pd.Timestamp("2015-01-01")) & (out <= latest)), how


# ------------------------------------------------------------------ reading files
def _norm(c: object) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(c).strip().lower()).strip("_")


KNOWN = {h for t in (PLAIN_SALES, PLAIN_STOCK) for hs in t.values() for h in hs} | {
    h for p in PRESETS.values() for hs in p["columns"].values() for h in hs}


def _with_header(rows: list[list[str]], known: set[str]) -> tuple[int, pd.DataFrame, int]:
    """Exports often carry a title or filter lines above the header: use the first 30 rows' best match."""
    score = [len({_norm(c) for c in r} & known) for r in rows[:30]]
    h = int(np.argmax(score)) if score else 0
    head = [_norm(c) or f"column_{i + 1}" for i, c in enumerate(rows[h])]
    body = [(r + [""] * len(head))[:len(head)] for r in rows[h + 1:] if any(str(c).strip() for c in r)]
    df = pd.DataFrame(body, columns=head, dtype=object)
    return max(score), df.loc[:, ~df.columns.duplicated()], h


def read_table(path: str, extra_headers: list[str] | None = None) -> tuple[pd.DataFrame, int]:
    """(every cell as text, lines skipped above the header) from a CSV, TSV or Excel file."""
    known = KNOWN | {_norm(h) for h in extra_headers or []}
    p = Path(path).expanduser()
    if p.suffix.lower() in (".xlsx", ".xlsm"):
        try:
            sheets = pd.read_excel(p, sheet_name=None, header=None, dtype=object)
        except ImportError as e:
            raise ValueError("reading Excel files needs openpyxl: uv pip install 'quick-commerce-agents[excel]', "
                             "or save the sheet as CSV") from e
        tables = [_with_header([["" if pd.isna(c) else str(c) for c in r] for r in s.to_numpy()], known)
                  for s in sheets.values() if len(s)]
        if not tables:
            raise ValueError(f"{p.name}: the file is empty")
        _, df, skipped = max(tables, key=lambda x: x[0])
    else:
        raw = p.read_bytes()
        if raw[:4] == b"PK\x03\x04" or raw[:2] == b"\xd0\xcf":
            raise ValueError(f"{p.name}: this is an Excel file; save it with the ending .xlsx, or as CSV")
        try:
            text = raw.decode("utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("cp1252", errors="replace")
        if not text.strip():
            raise ValueError(f"{p.name}: the file is empty")
        first = "\n".join(text.splitlines()[:30])
        sep = max(",\t;|", key=first.count)
        _, df, skipped = _with_header(list(csv.reader(io.StringIO(text), delimiter=sep)), known)
    if df.empty:
        raise ValueError(f"{p.name}: there are no rows under the header")
    return df, skipped


def _recognise(columns: list[str]) -> tuple[str, str] | None:
    for key, preset in PRESETS.items():
        if set(preset["signature"]) <= set(columns):
            return key
    return None


def _choose(raw: pd.DataFrame, wanted: dict[str, list[str]]) -> pd.DataFrame:
    """Rename to the target names, first accepted header wins."""
    out = {}
    for target, headers in wanted.items():
        for h in headers:
            if h in raw.columns:
                out[target] = raw[h]
                break
    return pd.DataFrame(out, index=raw.index)


def as_text(s: pd.Series) -> pd.Series:
    """Trimmed text, with every kind of blank as ''."""
    def one(v: object) -> str:
        t = "" if pd.isna(v) else re.sub(r"\s+", " ", str(v)).strip()
        return "" if t.lower() in ("nan", "none", "null") else t
    return pd.Series([one(v) for v in s], index=s.index, dtype=object)


def _city(s: pd.Series) -> pd.Series:
    t = as_text(s)
    return t.str.lower().map(CITY_NAMES).fillna(t.str.title())


def _examples(s: pd.Series) -> str:
    return ", ".join(repr(str(v)) for v in s.drop_duplicates().head(3))


# ------------------------------------------------------------------ one file
def _open(path: str, app: str | None, mapping: dict | None, dates: str | None, kind: str | None) -> dict:
    """One file with its columns renamed, before any cleaning."""
    cols = (mapping or {}).get("columns", {})
    raw, skipped = read_table(path, list(cols.values()))
    name = Path(path).name
    notes = [f"{name}: skipped {skipped} line(s) above the header"] if skipped else []
    found = None
    if mapping:
        app, kind = mapping.get("app", app), mapping.get("kind", kind or "sales")
        absent = [v for v in cols.values() if _norm(v) not in raw.columns]
        if absent:
            raise ValueError(f"{name}: the mapping names columns that are not in the file: {absent}. "
                             f"The file has: {list(raw.columns)}")
        df = _choose(raw, {k: [_norm(v)] for k, v in cols.items()})
        dates = dates or mapping.get("dates")
    else:
        found = _recognise(list(raw.columns))
        if found and (kind is None or kind == found[1]):
            preset = PRESETS[found]
            app, kind = app or found[0], found[1]
            df = _choose(raw, preset["columns"])
            dates = dates or preset.get("dates")
            notes.append(f"{name}: read as a {found[0]} {kind} export (columns recognised, not checked by {found[0]})")
        else:
            found = None
            if kind is None:
                stockish = any(h in raw.columns for h in PLAIN_STOCK["on_hand"])
                kind = "stock" if stockish and not any(h in raw.columns for h in PLAIN_SALES["units"]) else "sales"
            df = _choose(raw, PLAIN_SALES if kind == "sales" else PLAIN_STOCK)
    if kind == "sales":
        if "store" not in df and "city" not in df:
            missing = ["store (or city)"]
        else:
            missing = []
        missing += [c for c in ("date", "units") if c not in df]
        missing += ["product"] if not {"product", "id", "name"} & set(df.columns) else []
        if missing:
            raise ValueError(f"{name}: missing column(s) {sorted(missing)}; need date, store or city, product, units. "
                             f"The file has: {list(raw.columns)}. If they have other names, write a mapping file: "
                             "qcom import --template")
    else:
        missing = [c for c in ("on_hand",) if c not in df]
        missing += ["item"] if not {"item", "id", "name"} & set(df.columns) else []
        missing += ["location or city"] if not {"location", "city"} & set(df.columns) else []
        if missing:
            raise ValueError(f"{name}: missing column(s) {missing}; need item, location, on_hand. "
                             f"The file has: {list(raw.columns)}")
        if "item" in df:
            df = df.rename(columns={"item": "product"})
    df = df.reset_index(drop=True)
    df["_raw"] = pd.util.hash_pandas_object(raw.reset_index(drop=True), index=False)
    for c in ("id", "name", "product"):
        if c in df:
            df[c] = as_text(df[c])
    return {"name": name, "app": app, "kind": kind, "dates": dates, "df": df, "notes": notes}


def _labels(files: list[dict], sku_map: str | None, out: Imported) -> None:
    """Give every row one product label. App ids are opaque and names change, so the id decides which rows
    belong together and its newest name is shown; two ids with one name keep the id in the label."""
    seen = [f["df"][["id", "name"]].assign(app=f["app"] or "", o=i) for i, f in enumerate(files)
            if {"id", "name"} <= set(f["df"].columns)]
    label = {}
    if seen:
        d = pd.concat(seen)
        d = d[(d["id"] != "") & (d["name"] != "")].drop_duplicates(["app", "id"], keep="last")
        clash = d.duplicated(["app", "name"], keep=False)
        label = {(a, i): f"{n} [{i}]" if c else n for a, i, n, c in zip(d["app"], d["id"], d["name"], clash)}
    own = {}
    if sku_map:
        m, _ = read_table(sku_map, ["app", "app_sku", "product"])
        if not {"app", "app_sku", "product"} <= set(m.columns):
            raise ValueError(f"{Path(sku_map).name}: need the columns app, app_sku, product")
        own = {(a.lower(), s): p for a, s, p in zip(as_text(m["app"]), as_text(m["app_sku"]), as_text(m["product"])) if p}
    unmapped = set()
    for f in files:
        df, app = f["df"], f["app"] or ""
        if "product" not in df:
            ids = df["id"] if "id" in df else df["name"]
            names = df["name"] if "name" in df else ids
            ids = ids.where(ids != "", names)
            df["product"] = [label.get((app, i), n or i) for i, n in zip(ids, names)]
        else:
            ids = names = df["product"]
        if own:
            mapped = [own.get((app.lower(), i)) or own.get((app.lower(), n)) for i, n in zip(ids, names)]
            unmapped |= {p for p, m_ in zip(df["product"], mapped) if m_ is None and p}
            df["product"] = [m_ or p for m_, p in zip(mapped, df["product"])]
    if unmapped:
        out.warnings.append(f"{len(unmapped)} SKUs are not in the SKU map and keep the app's own name: "
                            f"{', '.join(sorted(unmapped)[:3])}")


def _place(df: pd.DataFrame, app: str | None) -> pd.DataFrame:
    """city is where purchase orders go. For an app export that is app + city, e.g. 'Zepto Mumbai'."""
    if "city" in df:
        df["city"] = _city(df["city"]) if app else as_text(df["city"])
        df["city"] = df["city"].where(df["city"] != "", "unknown")
        if app:
            df["city"] = app + " " + df["city"]
    else:
        df["city"] = app or "all"
    if "store" in df:
        df["store"] = as_text(df["store"])
        if app:
            df["store"] = (df["city"] + " " + df["store"]).where(df["store"] != "", "")
    else:
        df["store"] = df["city"]
    return df


def _drop(df: pd.DataFrame, bad: pd.Series, what: str, name: str, values: pd.Series, out: Imported) -> pd.DataFrame:
    if not bad.any():
        return df
    text = f"{name}: {int(bad.sum()):,} of {len(df):,} rows have {what} ({_examples(values[bad])})"
    if bad.mean() > MAX_UNREADABLE:
        raise ValueError(text + "; too many to go on")
    out.warnings.append(text + "; left out")
    out.dropped += int(bad.sum())
    return df[~bad]


# ------------------------------------------------------------------ sales
def _clean_sales(f: dict, repeats: str, out: Imported) -> pd.DataFrame:
    name, df = f["name"], f["df"]
    try:
        d, how = to_dates(df["date"], f["dates"])
    except ValueError as e:
        raise ValueError(f"{name}: {e}") from e
    if how != "year first":
        out.notes.append(f"{name}: dates read {how} ({df['date'].iloc[0]} = {d.iloc[0]:%d %b %Y})"
                         if pd.notna(d.iloc[0]) else f"{name}: dates read {how}")
    df = df.assign(_date=d)
    df = _drop(df, d.isna(), "no usable date", name, df["date"], out)
    df = df.assign(date=df["_date"]).drop(columns="_date")
    df = _drop(df, df["product"] == "", "no product", name, df["product"], out)
    df = _place(df.copy(), f["app"])
    df = _drop(df, df["store"] == "", "no store", name, df["store"], out)
    text = as_text(df["units"])
    units = to_number(text)
    df = _drop(df.assign(units=units), units.isna() & (text != ""), "units that are not a number", name, text, out)
    if (blank := int(df["units"].isna().sum())):
        out.warnings.append(f"{name}: {blank:,} rows have blank units; those days are treated as unknown, not as zero")
    neg = df["units"] < 0
    if neg.any():
        out.warnings.append(f"{name}: {int(neg.sum()):,} rows have negative units ({df.loc[neg, 'units'].sum():,.0f} in all); "
                            "read as returns and taken off that day's sales, never below zero")
    if "oos_hours" in df:
        t = as_text(df["oos_hours"])
        h = to_number(t)
        h = h.where(h.between(0, 24))
        if h.max() > SELLING_HOURS:
            out.warnings.append(f"{name}: oos_hours goes up to {h.max():g}, so it was read as hours out of 24 and "
                                f"scaled to the {SELLING_HOURS} selling hours")
            h = h * SELLING_HOURS / 24
        if (bad := int(h.isna().sum())):
            out.warnings.append(f"{name}: {bad:,} rows have no usable oos_hours; stock on those days is unknown and counted "
                                "as in stock, so lost sales may be understated")
        df["oos_hours"] = h
    for c, default in (("discount", 1.0), ("holiday", 0.0), ("activity", 0.0)):
        if c in df:
            t = as_text(df[c])
            v = to_number(t)
            if (bad := int((v.isna() & (t != "")).sum())):
                out.warnings.append(f"{name}: {bad:,} rows have a {c} that is not a number; read as {default:g}")
            df[c] = v.fillna(default)
    if "category" in df:
        c = as_text(df["category"])
        df["category"] = c.where(c != "", "unknown")
    else:
        df["category"] = "all"
    return _one_row_per_day(df, name, repeats, out)


def _one_row_per_day(df: pd.DataFrame, name: str, repeats: str, out: Imported) -> pd.DataFrame:
    key = ["date", "city", "store", "product"]
    multi = df.duplicated(key, keep=False)
    if multi.any():
        same = df.duplicated(key + ["_raw"], keep=False)
        # Whole rows repeated and nothing else repeated: a file pasted twice. Rows of single units are the
        # exception, because two customers buying one each also look identical.
        pasted = bool((multi == same).all()) and (df.loc[multi, "units"] > 1).mean() > 0.5
        if repeats == "drop" or (repeats == "auto" and pasted):
            before = len(df)
            df = df.drop_duplicates(key + ["_raw"])
            out.warnings.append(f"{name}: {before - len(df):,} rows are exact copies of another row and were counted once; "
                                "if they are separate sales, use --repeats sum")
        if df.duplicated(key).any():
            out.notes.append(f"{name}: {len(df):,} rows added up to {len(df.drop_duplicates(key)):,} "
                             "(one per day, place and SKU)")
    if not df.duplicated(key).any():
        df = df[key + [c for c in ["category", "units"] + EXTRAS if c in df]]
    else:
        g = df.groupby(key, sort=False)
        df = pd.concat([g["units"].sum(min_count=1), g["category"].last()]
                       + [g[c].mean() if c == "discount" else g[c].max() for c in EXTRAS if c in df], axis=1).reset_index()
    return df.assign(units=df["units"].clip(lower=0))


def _fill_quiet_days(df: pd.DataFrame, mode: str, out: Imported) -> pd.DataFrame:
    """Most sales exports only have rows for days with a sale. Then a missing row is a day with zero sales,
    and leaving it out would overstate demand. From an SKU's first sale to the end of the file, or to its
    last sale if that was over four weeks before the end (probably delisted)."""
    zeros = bool((df["units"] == 0).any())
    days = pd.DatetimeIndex(np.sort(df["date"].unique()))
    key = ["city", "store", "product"]
    g = df.groupby(key)["date"].agg(["min", "max"])
    last = g["max"].where(g["max"] < days[-1] - pd.Timedelta(days=28), days[-1])
    a, b = days.get_indexer(g["min"]), days.get_indexer(last)
    absent = int((b - a + 1).sum()) - len(df)
    if absent <= 0:
        return df
    if mode == "auto" and absent <= out.dropped:
        out.notes.append(f"{absent:,} SKU-days have no row, no more than the rows left out above; treated as unknown, not zero")
        return df
    if mode == "not-listed" or (mode == "auto" and zeros):
        why = "as asked" if mode == "not-listed" else "because the file does have rows with zero units"
        out.notes.append(f"{absent:,} SKU-days have no row; read as not listed that day, {why}")
        return df
    n = b - a + 1
    pos = np.repeat(a, n) + np.arange(n.sum()) - np.repeat(np.cumsum(n) - n, n)
    full = g.reset_index()[key].loc[np.repeat(np.arange(len(g)), n)].reset_index(drop=True)
    full["date"] = days[pos]
    df = full.merge(df, on=key + ["date"], how="left", indicator=True)
    new = df.pop("_merge") == "left_only"
    df.loc[new, "units"] = 0.0
    df["category"] = df["category"].fillna(df["product"].map(df.dropna(subset=["category"]).drop_duplicates("product")
                                                             .set_index("product")["category"]))
    for c, default in (("discount", 1.0), ("activity", 0.0)):
        if c in df:
            df[c] = df[c].fillna(default)
    if "holiday" in df:
        df["holiday"] = df.groupby("date")["holiday"].transform("max")
    out.warnings.append(f"{absent:,} SKU-days have no row and were read as zero sales"
                        + ("" if zeros else ", because the file has no zero-unit rows at all")
                        + "; if those SKUs were not listed on those days, use --missing-days not-listed")
    return df


def _look_for_oddities(df: pd.DataFrame, out: Imported) -> None:
    pos = df[df["units"] > 0]
    pos = pos.assign(times=pos["units"] / pos.groupby(["city", "store", "product"])["units"].transform("median"))
    odd = pos[(pos["units"] >= 50) & (pos["times"] > 8)]
    if len(odd):
        o = odd.sort_values("times", ascending=False).iloc[0]
        out.warnings.append(f"{len(odd):,} day(s) sold over 8 times the usual for that SKU and place, for example "
                            f"{o['product']} at {o['store']} on {o['date']:%d %b %Y}: {o['units']:,.0f}, usually about "
                            f"{o['units'] / o['times']:,.0f}. Kept as they are; check for typing errors")
    per_day = df.groupby("date")["units"].sum()
    gone = pd.date_range(per_day.index[0], per_day.index[-1]).difference(per_day.index)
    if len(gone):
        out.warnings.append(f"{len(gone)} whole day(s) are missing from the file, first {gone[0]:%d %b %Y}; treated as unknown")
    if len(per_day) >= 15:
        usual = per_day.iloc[-15:-1].median()
        if per_day.iloc[-1] < 0.4 * usual:
            out.warnings.append(f"the last day, {per_day.index[-1]:%d %b %Y}, has {per_day.iloc[-1]:,.0f} units against "
                                f"about {usual:,.0f} on a usual day; if that day was not over, export up to the day before")


# ------------------------------------------------------------------ stock
def _clean_stock(f: dict, out: Imported) -> pd.DataFrame:
    name, df = f["name"], f["df"].copy()
    if "date" in df:
        d, _ = to_dates(df["date"], f["dates"])
        if d.notna().any():
            df = df[(d.dt.normalize() == d.max().normalize())]
            out.notes.append(f"{name}: stock as of {d.max():%d %b %Y}, the newest date in the file")
    app = f["app"]
    if "location" not in df:
        df = _place(df, app)
        df["location"] = df["city"]
    df["location"] = as_text(df["location"])
    df["item"] = df["product"]
    df["on_hand"] = to_number(as_text(df["on_hand"]))
    if "on_hand_2" in df:
        df["on_hand"] = df["on_hand"] + to_number(as_text(df["on_hand_2"]))
        out.notes.append(f"{name}: on hand = {app}'s warehouse stock + dark-store stock")
    elif app == "Instamart":
        out.warnings.append(f"{name}: this export has warehouse stock only; units already in dark stores are not counted, "
                            "so orders may be too high")
    df["on_order"] = to_number(as_text(df["on_order"])) if "on_order" in df else np.nan
    df = df[df["item"] != ""]
    if not app:
        return df[["item", "location", "on_hand", "on_order"]]          # repeated rows are reported later, not added
    g = df.groupby(["item", "location"], sort=False)                     # an app lists each facility on its own row
    return pd.concat([g["on_hand"].agg(lambda s: s.sum(skipna=False)), g["on_order"].sum(min_count=1)], axis=1).reset_index()


# ------------------------------------------------------------------ the whole import
def load(paths: list[str], app: str | None = None, mapping: str | dict | None = None, sku_map: str | None = None,
         dates: str | None = None, repeats: str = "auto", missing_days: str = "auto", kind: str | None = None) -> Imported:
    """Read one or more exports, from one or several apps, into one clean sales table and one stock table.

    dates: 'dmy' or 'mdy' when the file does not settle it. repeats: 'auto', 'sum' or 'drop' for identical
    rows. missing_days: 'auto', 'zero' or 'not-listed' for SKU-days without a row.
    """
    for value, allowed in ((dates, (None, "dmy", "mdy")), (repeats, ("auto", "sum", "drop")),
                           (missing_days, ("auto", "zero", "not-listed"))):
        if value not in allowed:
            raise ValueError(f"{value!r} is not one of {[a for a in allowed if a]}")
    if isinstance(mapping, str):
        try:
            mapping = json.loads(Path(mapping).expanduser().read_text())
        except json.JSONDecodeError as e:
            raise ValueError(f"the mapping file is not valid JSON: {e}") from e
    out = Imported()
    files = [_open(p, app, mapping, dates, kind) for p in paths]
    for f in files:
        out.notes += f["notes"]
    _labels(files, sku_map, out)
    sales = [_clean_sales(f, repeats, out).assign(_file=i, _app=f["app"] or "") for i, f in enumerate(files)
             if f["kind"] == "sales"]
    stock = [_clean_stock(f, out) for f in files if f["kind"] == "stock"]
    if sales:
        df = pd.concat(sales, ignore_index=True)
        key = ["date", "city", "store", "product"]
        twice = df.duplicated(key, keep="last")
        if twice.any():
            out.warnings.append(f"{int(twice.sum()):,} SKU-days are in more than one file; the last file given was used")
            df = df[~twice]
        # One category per SKU, or a renamed category would split its history in two.
        df["category"] = df["product"].map(df.sort_values("date", kind="stable").groupby("product")["category"].last())
        # Each app has its own first and last day, and its own habit about zero rows.
        parts = []
        for name, part in df.groupby("_app", sort=False):
            one = Imported(dropped=out.dropped)
            parts.append(_fill_quiet_days(part.drop(columns=["_file", "_app"]), missing_days, one))
            _look_for_oddities(parts[-1], one)
            tag = f"{name}: " if name and df["_app"].nunique() > 1 else ""
            out.notes += [tag + n for n in one.notes]
            out.warnings += [tag + w for w in one.warnings]
        ends = df.groupby("_app")["date"].max()
        if ends.nunique() > 1:
            out.warnings.append("the exports end on different days (" + ", ".join(f"{a} {d:%d %b %Y}" for a, d in ends.items())
                                + "); orders for the older ones use older sales")
        df = pd.concat(parts, ignore_index=True)
        if "oos_hours" not in df:
            out.notes.append("no out-of-stock hours in the export: lost sales cannot be measured")
        cols = SALES_COLUMNS + [c for c in EXTRAS if c in df]
        out.sales = df[cols].sort_values(["city", "store", "product", "date"]).reset_index(drop=True)
    if stock:
        out.stock = pd.concat(stock, ignore_index=True)
    return out


# ------------------------------------------------------------------ products
def read_products(path: str) -> pd.DataFrame:
    """product, plus any of price, unit_cost, commission_rate, lead_time, case_pack, moq, shelf_life_days."""
    df, _ = read_table(path, ["product", "price", "unit_cost", "commission_rate", "case_pack", "moq"])
    if "product" not in df:
        raise ValueError(f"{Path(path).name}: needs a product column; the file has {list(df.columns)}")
    df["product"] = as_text(df["product"])
    df = df[df["product"] != ""].reset_index(drop=True)
    for c in ("price", "unit_cost", "commission_rate", "lead_time", "case_pack", "moq", "shelf_life_days"):
        if c in df:
            text = as_text(df[c])
            df[c] = to_number(text)
            if (bad := df[c].isna() & (text != "")).any():
                raise ValueError(f"{Path(path).name}: {c} {text[bad].iloc[0]!r} for {df.loc[bad, 'product'].iloc[0]} is not a number")
    if "commission_rate" in df and (df["commission_rate"] > 1).any():
        raise ValueError(f"{Path(path).name}: commission_rate must be a share, for example 0.2 for 20%")
    return df
