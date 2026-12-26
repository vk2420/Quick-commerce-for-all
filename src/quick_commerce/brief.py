"""The daily brief: one page, three answers, each with its reason.

    1. Reorders  what to order today and why (stock must last until the next order arrives)
    2. Risks     dark-store SKUs most likely to run out tomorrow
    3. Changes   SKUs that sold clearly more or less than usual this week

Every line says which numbers produced it, so a founder can disagree with a
reason rather than with a black box. Sources, from arguments or brief.json:

- risks:    a daily sales CSV with oos_hours; the list is the 5% of store x SKU
            pairs most likely to lose sales tomorrow (see docs/quick-commerce.md)
- reorders: a stock CSV (item, location, on_hand, on_order). Demand comes from the
            sales file with stockout hours added back, so a SKU that sold little
            because it was empty is not under-ordered again.

`qcom brief --demo` builds a fictional brand and runs both.
"""

from __future__ import annotations

import json
import warnings

import numpy as np
import pandas as pd

from . import data, engine, importer, orders, workspace

CONFIG_FILE = "brief.json"


# ------------------------------------------------------- risks (dark stores)
def risks(panel: data.Panel, top: int = 10, recent_days: int = 7,
          list_share: float = 0.05, demand: np.ndarray | None = None) -> tuple[dict, np.ndarray]:
    """Store x SKU pairs most likely to lose sales tomorrow, with a refill suggestion.

    The list is the top list_share of listed pairs by P(runs out tomorrow) x units
    lost if it does (engine.stockout_risk). It used to hold every pair that ran out
    twice in a week, which on open dark-store data was 81% of everything.
    """
    demand = engine.recover_demand(panel) if demand is None else demand
    sales = np.nan_to_num(panel.sales)
    listed = ~np.isnan(panel.sales)
    d = np.nan_to_num(demand)
    r = slice(-recent_days, None)
    lost7 = np.where(listed[:, r], d[:, r] - sales[:, r], 0).sum(1)
    last28 = slice(-28, None)
    ran_out = listed[:, last28] & (np.nan_to_num(panel.in_stock_share[:, last28], nan=1) < engine.CLEAN)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        # On a day the shelf emptied, units sold = what was put on it: the refill actually used.
        refill = np.nanmedian(np.where(ran_out, sales[:, last28], np.nan), axis=1)
        need_p90 = np.nanquantile(np.where(listed[:, last28], d[:, last28], np.nan), 0.9, axis=1)
    risk = engine.stockout_risk(panel, demand, list_share=list_share)
    total_lost = float(lost7.sum())
    rows = []
    for i, x in zip(risk.index[:top], risk.head(top).itertuples()):
        why = (f"ran out on {x.stockout_days_last7} of the last 7 days"
               f"{', including yesterday' if x.ran_out_yesterday else ''}; pairs like that ran out the next day "
               f"{x.p_out_tomorrow:.0%} of the time here; if it does, about {x.expected_lost_if_out:.1f} units are lost "
               f"({x.mean_daily_demand_last7:.1f} a day, {1 - x.in_stock_share_last7:.0%} of it in empty hours)")
        do = "check the shelf and the next delivery"
        if np.isfinite(refill[i]) and np.isfinite(need_p90[i]) and need_p90[i] > refill[i]:
            why += f"; on days it ran out it sold about {refill[i]:.0f} (the refill it gets), demand reaches {np.ceil(need_p90[i]):.0f} on 1 day in 10"
            do = f"raise the daily refill from about {refill[i]:.0f} to {np.ceil(need_p90[i]):.0f} units"
        rows.append({"store": x.store, "city": x.city, "product": x.product,
                     "p_out_tomorrow": round(float(x.p_out_tomorrow), 3),
                     "expected_lost_tomorrow": round(float(x.score), 1),
                     "lost_units_last7": round(float(lost7[i]), 1), "because": why, "do": do})
    out = {"source": panel.source, "series_at_risk": int(len(risk)), "series": int(panel.n),
           "list_share": list_share, "expected_lost_tomorrow": round(float(risk["score"].sum()), 1),
           "lost_units_last7": round(total_lost, 1),
           "lost_share_last7": round(total_lost / max(float(np.where(listed[:, r], d[:, r], 0).sum()), 1e-9), 4),
           "rows": rows,
           "method": ("rank = P(runs out tomorrow | stockout days in last 7, ran out yesterday, from this site's last 28 days) "
                      "x recovered demand x (1 - in-stock share), last 7 days (engine.stockout_risk)")}
    return out, demand


# ----------------------------------------------------------------- reorders
def reorders(panel: data.Panel, demand: np.ndarray, stock: pd.DataFrame, level: str, top: int = 15, **settings) -> dict:
    """orders.plan as a section of the page, with the full list and the purchase orders as files."""
    df, info = orders.plan(panel, demand, stock, level, **settings)
    lines = df[df["order_qty"] > 0]
    cols = ["location", "item", "order_qty", "cases", "case_pack", "on_hand", "on_order", "daily_demand", "cover_days",
            "target_days", "lead_time", "urgent"] + [c for c in ("order_value",) if c in df] + ["because"]
    # One block per location: each is a purchase order to one warehouse.
    po = lines.sort_values(["location", "urgent", "item"], ascending=[True, False, True])[cols]
    path = workspace.save(po.round(2), "purchase_orders.csv")
    by = lines.groupby("location").agg(lines=("item", "size"), units=("order_qty", "sum"), urgent=("urgent", "sum"))
    if "order_value" in lines:
        by["value"] = lines.groupby("location")["order_value"].sum(min_count=1)
    by = by.sort_values("units", ascending=False).reset_index()
    rows = [{"item": o.item, "location": o.location, "order_qty": float(o.order_qty), "because": o.because}
            for o in lines.head(top).itertuples()]
    return {"lines": int(len(lines)), "units": float(lines["order_qty"].sum()), "urgent_lines": int(lines["urgent"].sum()),
            "checked": int(len(df)), **info, "stock_level": level, "rows": rows,
            "purchase_orders": json.loads(by.to_json(orient="records")), "file": str(path),
            "method": "order = daily demand x (lead time + days between orders + safety days) - stock and open orders (orders.plan)"}


# ----------------------------------------------------------------- what changed
def changes(panel: data.Panel, top: int = 5) -> dict | None:
    """SKUs whose last 7 days moved further from their usual week than this brand's weeks normally move.

    usual week = mean of the four weeks before. The normal wobble grows with the square root of sales and is
    measured on the brand's own SKUs. A change is listed when it is over 3 times that wobble; "best week of the
    last five" would be true by luck for one SKU in five.
    """
    if len(panel.dates) < 35:
        return None
    ids, g = orders.location_groups(panel, "city")
    y = orders.to_locations(panel.sales, g, len(ids))[:, -35:]
    full = (~np.isnan(y)).all(axis=1)                       # a new listing or a missing day is not a change in demand
    weeks = np.nan_to_num(y).reshape(len(ids), 5, 7).sum(axis=2)
    now, usual = weeks[:, 4], weeks[:, :4].mean(axis=1)
    full &= usual > 0
    if not full.any():
        return None
    wobble = max(1.0, float((weeks[full, :4].var(axis=1, ddof=1) / usual[full]).mean()))
    sd = np.sqrt(wobble * np.maximum(usual, 1) * 1.25)      # 1.25: the usual week is itself a mean of only four
    diff = now - usual
    rows = []
    for name, m, sign in (("up", full & (diff > 3 * sd), -1), ("down", full & (diff < -3 * sd), 1)):
        idx = np.flatnonzero(m)
        for i in idx[np.argsort(sign * diff[idx], kind="stable")][:top]:
            before = weeks[i, :4]
            rows.append({"direction": name, "item": ids["item"][i], "location": ids["location"][i],
                         "units_last7": round(float(now[i]), 1), "usual_week": round(float(usual[i]), 1),
                         "because": f"{now[i]:,.0f} units in the last 7 days; the four weeks before ran from "
                                    f"{before.min():,.0f} to {before.max():,.0f}, and a normal week lands within "
                                    f"{3 * sd[i]:,.0f} of {usual[i]:,.0f}"})
    return {"rows": rows, "up": int((full & (diff > 3 * sd)).sum()), "down": int((full & (diff < -3 * sd)).sum()),
            "compared": int(full.sum()),
            "method": "last 7 days against the mean of the four weeks before; listed if over 3 times the normal wobble"}


# -------------------------------------------------------------------- the brief
def load_config() -> dict:
    p = workspace.path(CONFIG_FILE)
    try:
        return json.loads(p.read_text()) if p.exists() else {}
    except json.JSONDecodeError as e:
        raise ValueError(f"{p} is not valid JSON: {e}") from e


def import_files(files: list[str], app: str | None = None, mapping: str | None = None, sku_map: str | None = None,
                 dates: str | None = None, repeats: str = "auto", missing_days: str = "auto") -> dict:
    """Clean exports with importer.load, save them, and point brief.json at them."""
    got = importer.load(files, app, mapping, sku_map, dates, repeats, missing_days)
    cfg = load_config()
    out: dict = {"notes": got.notes, "warnings": got.warnings, "files": []}
    if got.sales is not None:
        s = got.sales
        data.from_sales(s, "the sales export", [], [])                # refuse now what the brief would refuse later
        cfg["sales"] = str(workspace.save(s, "my_sales.csv"))
        out["files"].append(cfg["sales"])
        out["sales"] = {"units": round(float(s["units"].sum()), 1), "skus": int(s["product"].nunique()),
                        "places": int(s["store"].nunique()), "days": [str(s["date"].min().date()), str(s["date"].max().date())],
                        "lost_sales_measured": bool("oos_hours" in s and s["oos_hours"].notna().any()),
                        "units_by_location": s.groupby("city")["units"].sum().round(1).sort_values(ascending=False).to_dict()}
        cfg["import_warnings"] = got.warnings
    if got.stock is not None:
        cfg["stock"] = str(workspace.save(got.stock, "my_stock.csv"))
        cfg.pop("stock_level", None)
        out["files"].append(cfg["stock"])
        out["stock"] = {"rows": int(len(got.stock)), "units_on_hand": round(float(got.stock["on_hand"].sum()), 1)}
        if got.sales is not None:
            known = set(zip(got.sales["product"], got.sales["city"])) | set(zip(got.sales["product"], got.sales["store"]))
            out["stock"]["rows_matching_sales"] = int(sum(k in known for k in zip(got.stock["item"], got.stock["location"])))
        else:
            cfg["import_warnings"] = cfg.get("import_warnings", []) + got.warnings
    workspace.home().mkdir(parents=True, exist_ok=True)
    workspace.path(CONFIG_FILE).write_text(json.dumps(cfg, indent=2))
    out["next"] = "qcom brief"
    out["report_markdown"] = _import_markdown(out)
    workspace.path("import_report.md").write_text(out["report_markdown"])
    return out


def _import_markdown(o: dict) -> str:
    L = ["# Import", ""]
    if "sales" in o:
        s = o["sales"]
        L += [f"**Sales:** {s['units']:,.0f} units, {s['skus']} SKUs, {s['places']} places, {s['days'][0]} to {s['days'][1]}. "
              "Compare the total with the app's own dashboard before you trust anything built on it.", "",
              "| where | units |", "|---|---:|"]
        L += [f"| {k} | {v:,.0f} |" for k, v in list(s["units_by_location"].items())[:20]] + [""]
    if "stock" in o:
        s = o["stock"]
        L += [f"**Stock:** {s['units_on_hand']:,.0f} units on hand in {s['rows']} rows"
              + (f", {s['rows_matching_sales']} of them match a SKU and place in the sales" if "rows_matching_sales" in s else "") + ".", ""]
    if o["warnings"]:
        L += ["**Check these:**", ""] + [f"- {w}" for w in o["warnings"]] + [""]
    if o["notes"]:
        L += ["What was done:", ""] + [f"- {n}" for n in o["notes"]] + [""]
    return "\n".join(L + ["Next: `qcom brief`"])


def build(sales: str | None = None, stock: str | None = None, stock_level: str | None = None,
          lead_time: int | None = None, fill_rate: float | None = None, missing_stock_is_zero: bool | None = None,
          order_every: int | None = None, safety_days: float | None = None, products: str | None = None,
          open_orders: str | None = None) -> dict:
    cfg = load_config()
    if sales and sales != cfg.get("sales"):
        cfg = {}                                # saved stock and settings belong to the saved sales file
    pick = lambda value, key, default=None: value if value is not None else cfg.get(key, default)
    sales, stock = pick(sales, "sales"), pick(stock, "stock")
    if not sales:
        raise ValueError("no sales file: run `qcom import FILE...` on your app exports, pass a file (date, store or city, "
                         f"product, units, oos_hours), save its path as \"sales\" in {workspace.path(CONFIG_FILE)}, "
                         "or run `qcom brief --demo`")
    out: dict = {"sections": [], "skipped": {}}
    panel = data.load_csv(sales)
    out["days"] = [str(panel.dates[0].date()), str(panel.dates[-1].date())]
    demand = engine.recover_demand(panel)
    if panel.stock_known:
        out["risks"], _ = risks(panel, demand=demand)
        out["sections"].append("risks")
    else:
        out["skipped"]["stockout risks"] = ("lost sales are not measured: the sales file has no oos_hours column. "
                                            "Orders below use plain sales, which are too low for SKUs that ran out")
    if stock:
        got = importer.load([stock], kind="stock")
        st = got.stock
        level = pick(stock_level, "stock_level") or _guess_level(panel, st)
        products, open_orders = pick(products, "products"), pick(open_orders, "open_orders")
        out["reorders"] = reorders(
            panel, demand, st, level, lead_time=pick(lead_time, "lead_time", 3), order_every=pick(order_every, "order_every", 7),
            fill_rate=pick(fill_rate, "fill_rate", 0.95), safety_days=pick(safety_days, "safety_days"),
            products=importer.read_products(products) if products else None,
            open_orders=importer.read_table(open_orders, ["qty"])[0] if open_orders else None,
            missing_is_zero=missing_stock_is_zero or cfg.get("missing_stock_is_zero", False))
        out["reorders"]["warnings"] = got.warnings + out["reorders"]["warnings"]
        out["sections"].append("reorders")
    else:
        out["skipped"]["reorders"] = "no stock file (item, location, on_hand, on_order)"
    if (ch := changes(panel)):
        out["changes"] = ch
        out["sections"].append("changes")
    else:
        out["skipped"]["what changed"] = "needs five weeks of sales"
    out["warnings"] = ([f"sales: {w}" for w in dict.fromkeys(cfg.get("import_warnings", []) + panel.warnings)]
                       + [f"reorders: {w}" for w in out.get("reorders", {}).get("warnings", [])])
    out["report_markdown"] = markdown(out)
    workspace.home().mkdir(parents=True, exist_ok=True)
    workspace.path("brief.md").write_text(out["report_markdown"])
    out["files"] = [str(workspace.path("brief.md"))] + ([out["reorders"]["file"]] if "reorders" in out else [])
    return out


def _guess_level(panel: data.Panel, stock: pd.DataFrame) -> str:
    locs = set(stock["location"].astype(str))
    hits = {lvl: len(locs & set(panel.keys[lvl].astype(str))) for lvl in ("city", "store")}
    return max(hits, key=hits.get)


def markdown(b: dict) -> str:
    L = [f"# Daily brief, sales up to {b['days'][1]}", ""]
    if "reorders" in b:
        r = b["reorders"]
        L.append(f"- **Orders:** {r['lines']} lines, {r['units']:,.0f} units, to {len(r['purchase_orders'])} locations; "
                 f"{r['urgent_lines']} will run out before today's order can arrive.")
    if "risks" in b:
        k = b["risks"]
        L.append(f"- **Stockout risks:** {k['series_at_risk']} store-SKUs most likely to lose sales tomorrow "
                 f"(top {k['list_share']:.0%}); {k['lost_units_last7']:,.0f} units ({k['lost_share_last7']:.0%} of demand) "
                 "lost this week.")
    if "changes" in b:
        c = b["changes"]
        L.append(f"- **This week:** of {c['compared']} SKU-cities, {c['up']} sold clearly more than usual and {c['down']} clearly less.")
    L += [f"- **{sec[:1].upper() + sec[1:]}:** skipped, {why}." for sec, why in b["skipped"].items()] + [""]
    if b.get("warnings"):
        L += ["**Check before you act:**", ""] + [f"- {w}" for w in b["warnings"]] + [""]
    n = 0
    if "reorders" in b:
        r, n = b["reorders"], n + 1
        safety = ", ".join(f"{v:g} day(s)" + (f" (lead time {k})" if len(r["safety_days"]) > 1 else "") for k, v in r["safety_days"].items())
        L += [f"## {n}. Orders ({r['stock_level']} level, top {len(r['rows'])} of {r['lines']})", "",
              "| item | location | order | because |", "|---|---|---:|---|"]
        L += [f"| {x['item']} | {x['location']} | {x['order_qty']:,.0f} | {x['because']} |" for x in r["rows"]]
        L += ["", f"Order every {r['order_every_days']} days, aim to serve {r['fill_rate']:.0%} of units. Safety: {safety}, from "
              f"{r['safety_from']}. Assumes orders arrive on time and in full.", "",
              "| purchase order to | lines | units | urgent |" + (" value |" if any(p.get("value") for p in r["purchase_orders"]) else ""),
              "|---|---:|---:|---:|" + ("---:|" if any(p.get("value") for p in r["purchase_orders"]) else "")]
        L += [f"| {p['location']} | {p['lines']} | {p['units']:,.0f} | {p['urgent']} |"
              + (f" {p['value']:,.0f} |" if p.get("value") else "") for p in r["purchase_orders"][:20]]
        L += ["", f"All lines: {r['file']}", ""]
    if "risks" in b:
        k, n = b["risks"], n + 1
        L += [f"## {n}. Stockout risks (top {len(k['rows'])} of {k['series_at_risk']})", "",
              "| store | SKU | chance it runs out tomorrow | lost last 7 days | because | do |",
              "|---|---|---:|---:|---|---|"]
        L += [f"| {x['store']} | {x['product']} | {x['p_out_tomorrow']:.0%} | {x['lost_units_last7']:,.0f} | {x['because']} | {x['do']} |"
              for x in k["rows"]]
        L += [""]
    if b.get("changes", {}).get("rows"):
        L += [f"## {n + 1}. What changed this week", "", "| SKU | where | last 7 days | usual week | because |", "|---|---|---:|---:|---|"]
        L += [f"| {x['item']} | {x['location']} | {x['units_last7']:,.0f} | {x['usual_week']:,.0f} | {x['because']} |"
              for x in b["changes"]["rows"]]
        L += [""]
    L += ["Every number above comes from the engines; the reasons show which inputs drove it. "
          "Disagree with a reason, not with the total: fix the input and re-run."]
    return "\n".join(L)


# ------------------------------------------------------------------------ demo
def demo(seed: int = 11) -> dict:
    """A fictional snack brand, then the brief. No data or keys needed; your own brief.json is left alone."""
    panel, _ = data.synthetic(seed=seed)
    k = panel.keys
    long = pd.DataFrame({
        "date": np.repeat(panel.dates.date.astype(str)[None, :], panel.n, 0).ravel(),
        "store": np.repeat(k["store"].to_numpy(), len(panel.dates)),
        "city": np.repeat(k["city"].to_numpy(), len(panel.dates)),
        "product": np.repeat(k["product"].to_numpy(), len(panel.dates)),
        "category": np.repeat(k["category"].to_numpy(), len(panel.dates)),
        "units": panel.sales.ravel(), "oos_hours": panel.oos_selling_hours.ravel()})
    long = long.dropna(subset=["units"])
    sales_path = workspace.save(long, "demo_sales.csv")
    # Brand stock held per city, somewhere between nearly empty and two weeks of sales.
    rng = np.random.default_rng(seed)
    city = long.groupby(["product", "city", "date"])["units"].sum().groupby(["product", "city"]).mean().reset_index()
    city["on_hand"] = np.round(city["units"] * rng.uniform(1, 20, len(city)))
    city["on_order"] = np.where(rng.random(len(city)) < 0.2, np.round(city["units"] * 3), 0)
    stock = city.rename(columns={"product": "item", "city": "location"})[["item", "location", "on_hand", "on_order"]]
    stock_path = workspace.save(stock, "demo_stock.csv")
    return build(str(sales_path), str(stock_path), "city", lead_time=3, order_every=7, fill_rate=0.95)
