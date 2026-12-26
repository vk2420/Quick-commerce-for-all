"""The daily brief: one page, two answers, each with its reason.

    1. Reorders  what to order today and why (min-max on recovered demand)
    2. Risks     dark-store SKUs most likely to run out tomorrow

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

from . import data, engine, inventory_sim, workspace
from .core import ValidationReport
from .inventory_data import DemandMatrix
from .inventory_sim import InventoryConfig

CONFIG_FILE = "brief.json"


# ------------------------------------------------------- risks (dark stores)
def risks(panel: data.Panel, top: int = 10, recent_days: int = 7,
          list_share: float = 0.05) -> tuple[dict, np.ndarray]:
    """Store x SKU pairs most likely to lose sales tomorrow, with a refill suggestion.

    The list is the top list_share of listed pairs by P(runs out tomorrow) x units
    lost if it does (engine.stockout_risk). It used to hold every pair that ran out
    twice in a week, which on open dark-store data was 81% of everything.
    """
    demand = engine.recover_demand(panel)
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
def demand_matrix(panel: data.Panel, demand: np.ndarray, level: str) -> DemandMatrix:
    """Recovered demand summed to item x location, where location is a city or a store."""
    k = panel.keys
    loc = k[level].astype(str).to_numpy()
    ids = pd.DataFrame({"item": k["product"].astype(str), "location": loc}).drop_duplicates()
    ids = ids.sort_values(["location", "item"]).reset_index(drop=True)
    idx = pd.MultiIndex.from_frame(ids).get_indexer(pd.MultiIndex.from_arrays([k["product"].astype(str), loc]))
    y = np.zeros((len(ids), len(panel.dates)))
    np.add.at(y, idx, np.nan_to_num(demand))
    return DemandMatrix(ids, panel.dates, y, ValidationReport("recovered_demand", len(ids), len(ids)))


def reorders(m: DemandMatrix, stock: pd.DataFrame, cfg: InventoryConfig | None = None, top: int = 15,
             missing_is_zero: bool = False) -> dict:
    cfg = cfg or InventoryConfig()
    params = inventory_sim.current_parameters(m, cfg, None)
    orders = inventory_sim.propose_orders(params, stock, cfg, missing_is_zero)
    workspace.save(orders, "brief_orders.csv")
    rows = []
    for o in orders.head(top).itertuples():
        rows.append({"item": o.item, "location": o.location, "order_qty": float(o.order_qty),
                     "because": (f"stock + on order {o.position:.0f} = {o.days_of_cover:.1f} days of cover at "
                                 f"{o.daily_demand:.1f} a day (stockout hours added back), at or below the reorder point "
                                 f"{o.min_reorder_point:.0f} that covers the {cfg.lead_time}-day lead time at "
                                 f"{cfg.fill_rate:.0%} fill; order up to {o.max_order_up_to:.0f}")})
    urgent = orders[orders["days_of_cover"] < cfg.lead_time]
    return {"lines": int(len(orders)), "units": float(orders["order_qty"].sum()),
            "urgent_lines": int(len(urgent)), "lead_time_days": cfg.lead_time, "fill_rate": cfg.fill_rate,
            "rows": rows, "warnings": orders.attrs["warnings"], "file": str(workspace.path("brief_orders.csv")),
            "method": "min-max per item and location on recovered demand (inventory_sim.current_parameters)"}


# -------------------------------------------------------------------- the brief
def load_config() -> dict:
    p = workspace.path(CONFIG_FILE)
    return json.loads(p.read_text()) if p.exists() else {}


def build(sales: str | None = None, stock: str | None = None, stock_level: str | None = None,
          lead_time: int | None = None, fill_rate: float | None = None,
          missing_stock_is_zero: bool | None = None) -> dict:
    cfg = load_config()
    sales = sales or cfg.get("sales")
    stock = stock or cfg.get("stock")
    if not sales:
        raise ValueError("no sales file: pass one (date, store, product, units, oos_hours), "
                         f"save its path as \"sales\" in {workspace.path(CONFIG_FILE)}, or run `qcom brief --demo`")
    out: dict = {"sections": ["risks"], "skipped": {}}
    panel = data.load_csv(sales)
    out["risks"], demand = risks(panel)
    if stock:
        st = pd.read_csv(stock, dtype={"item": str, "location": str})
        level = stock_level or cfg.get("stock_level") or _guess_level(panel, st)
        ic = InventoryConfig(lead_time=lead_time or cfg.get("lead_time", 3),
                             review_period=1, fill_rate=fill_rate or cfg.get("fill_rate", 0.95))
        out["reorders"] = reorders(demand_matrix(panel, demand, level), st, ic,
                                  missing_is_zero=missing_stock_is_zero or cfg.get("missing_stock_is_zero", False))
        out["reorders"]["stock_level"] = level
        out["sections"].append("reorders")
    else:
        out["skipped"]["reorders"] = "no stock file (item, location, on_hand, on_order)"
    out["warnings"] = [f"reorders: {w}" for w in out.get("reorders", {}).get("warnings", [])]
    out["report_markdown"] = markdown(out)
    workspace.home().mkdir(parents=True, exist_ok=True)
    workspace.path("brief.md").write_text(out["report_markdown"])
    out["files"] = [str(workspace.path("brief.md"))] + ([out["reorders"]["file"]] if "reorders" in out else [])
    return out


def _guess_level(panel: data.Panel, stock: pd.DataFrame) -> str:
    locs = set(stock["location"].astype(str))
    hits = {lvl: len(locs & set(panel.keys[lvl].astype(str))) for lvl in ("store", "city")}
    return max(hits, key=hits.get)


def markdown(b: dict) -> str:
    L = ["# Daily brief", ""]
    head = []
    if "reorders" in b:
        r = b["reorders"]
        head.append(f"**Reorders:** {r['lines']} lines, {r['units']:,.0f} units; {r['urgent_lines']} have less cover than "
                    f"the {r['lead_time_days']}-day lead time.")
    if "risks" in b:
        k = b["risks"]
        head.append(f"**Stockout risks:** {k['series_at_risk']} store-SKUs most likely to lose sales tomorrow "
                    f"(top {k['list_share']:.0%}); {k['lost_units_last7']:,.0f} units ({k['lost_share_last7']:.0%} of demand) "
                    "lost this week.")
    L += [f"- {h}" for h in head] + [""]
    if b.get("warnings"):
        L += ["**Check before you act:**", ""] + [f"- {w}" for w in b["warnings"]] + [""]
    if "reorders" in b:
        r = b["reorders"]
        L += [f"## 1. Reorders ({r['stock_level']} level, top {len(r['rows'])} of {r['lines']})", "",
              "| item | location | order | because |", "|---|---|---:|---|"]
        L += [f"| {x['item']} | {x['location']} | {x['order_qty']:,.0f} | {x['because']} |" for x in r["rows"]]
        L += ["", f"All lines: {r['file']}", ""]
    if "risks" in b:
        k = b["risks"]
        L += [f"## 2. Stockout risks (top {len(k['rows'])} of {k['series_at_risk']})", "",
              "| store | SKU | chance it runs out tomorrow | lost last 7 days | because | do |",
              "|---|---|---:|---:|---|---|"]
        L += [f"| {x['store']} | {x['product']} | {x['p_out_tomorrow']:.0%} | {x['lost_units_last7']:,.0f} | {x['because']} | {x['do']} |"
              for x in k["rows"]]
        L += [""]
    for sec, why in b["skipped"].items():
        L.append(f"- skipped {sec}: {why}")
    L += ["", "Every number above comes from the engines; the reasons show which inputs drove it. "
          "Disagree with a reason, not with the total: fix the input and re-run."]
    return "\n".join(L)


# ------------------------------------------------------------------------ demo
def demo(seed: int = 11) -> dict:
    """A fictional snack brand, then the brief. No data or keys needed."""
    home = workspace.home()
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
    (home / CONFIG_FILE).write_text(json.dumps({"sales": str(sales_path), "stock": str(stock_path),
                                                "stock_level": "city", "lead_time": 3, "fill_rate": 0.95}, indent=2))
    return build()
