"""Quick commerce pack: SKU calls, lost sales to stockouts and demand forecasts for
brands selling through dark stores (Blinkit, Zepto, Swiggy Instamart and the like).

Agents run in a fixed order with named outputs, the way a sequential pipeline does:

    Data  ->  Demand recovery  ->  Availability  ->  Forecast  ->  SKU scorecard
                                                                      |
                                       assistant (explains, never computes)

Every MCP tool returns ``receipts``: the source file, the series and dates
used and the formula behind each number, so an answer can be traced back.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Callable

import numpy as np
import pandas as pd

from . import brief, data, engine, intraday, workspace

INSTRUCTIONS = (
    "For what to act on today, call qcom_brief (demo=True when the user has no data yet) and present it "
    "as is: headline lines first, then every warning, then the tables. Each row carries a 'because' with the "
    "numbers that produced it; quote it when asked why, and never change an order or a refill yourself. "
    "During the day, call qcom_refill on an hourly export (demo=True with no data) for what will run out by tonight. "
    "Present the empty pairs first, then the likely ones, with every warning; if its backtest says a simple rule did "
    "as well, say so. "
    "Quick commerce analysis for dark store owners and brands. Every number comes from these tools: never "
    "estimate lost sales, in-stock rates, forecasts or SKU calls yourself, and quote the "
    "receipts when asked how a number was made. Start with qcom_analyse on the sales file "
    "(or qcom_demo with no data). Then use qcom_sku for one SKU's numbers and qcom_where_lost "
    "for the dark stores or cities losing the most units. Say that demand on stockout days "
    "is an estimate, and give the masking test or truth check result when trust is asked about."
)


@dataclass
class Pack:
    """Tools and instructions for an MCP server. Same fields as a pack in Supply-chain-system, so its
    server can load this one through the entry point in pyproject.toml."""
    name: str
    description: str
    tools: list[Callable] = field(default_factory=list)
    instructions: str = ""


def _load(sales_file: str, eval_file: str | None = None, sample_series: int | None = None) -> data.Panel:
    paths = [sales_file] + ([eval_file] if eval_file else [])
    if sales_file.endswith(".parquet"):
        return data.load_freshretailnet(*paths, sample_series=sample_series)
    return data.load_csv(sales_file)


def run(panel: data.Panel, truth: np.ndarray | None = None, products_file: str | None = None,
        test_days: int = 7, title: str | None = None) -> dict:
    products = pd.read_csv(products_file) if products_file else None
    r = engine.analyse(panel, test_days, truth, products)
    md = engine.report_markdown(r, title or f"Quick commerce analysis: {panel.source}")
    home = workspace.home()
    home.mkdir(parents=True, exist_ok=True)
    (home / "qcom_report.md").write_text(md)
    files = [str(home / "qcom_report.md"),
             str(workspace.save(r["scorecard"], "qcom_sku_scorecard.csv"))]
    risk = r["risk_list"].drop(columns=["score"]).round(4)
    files.append(str(workspace.save(risk, "qcom_stockout_risk.csv")))
    for by in ("store", "city"):
        files.append(str(workspace.save(r["availability"][by], f"qcom_availability_by_{by}.csv")))
    summary = _summary(r)
    (home / "qcom_summary.json").write_text(json.dumps(summary, indent=2, default=float))
    files.append(str(home / "qcom_summary.json"))
    return {"report_markdown": md, "summary": summary, "files": files}


def _summary(r: dict) -> dict:
    s = r["availability"]["series"]
    fb = r.get("forecast_backtest")
    out = {"series": int(len(s)), "demand_units": round(float(s["demand"].sum()), 1),
           "lost_units": round(float(s["lost_units"].sum()), 1),
           "lost_share": round(float(s["lost_units"].sum() / max(s["demand"].sum(), 1e-9)), 4),
           "sku_calls": r["scorecard"]["call"].value_counts().to_dict(),
           "masking_test": r.get("masking_test"), "truth_check": r.get("truth_check"),
           "receipts": r["receipts"]}
    if fb:
        out["forecast_backtest"] = {k: fb[k] for k in ("test_window", "validation_window", "protocol",
                                                       "level_window_days", "series_days", "scores",
                                                       "vs_true_demand") if k in fb}
    if r.get("risk_backtest"):
        out["risk_backtest"] = r["risk_backtest"]
    return out


# ---------------------------------------------------------------- MCP tools
def qcom_demo(seed: int = 11) -> dict:
    """Run the whole pack on a fictional snack brand with hidden true demand. No data or keys needed.

    Shows the lost-sales estimate and the forecast graded against the truth.
    """
    p, truth = data.synthetic(seed=seed)
    out = run(p, truth, title="Quick commerce demo: fictional snack brand")
    return {"summary": out["summary"], "files": out["files"]}


def qcom_analyse(sales_file: str, eval_file: str | None = None, products_file: str | None = None,
                 sample_series: int | None = None, test_days: int = 7) -> dict:
    """Analyse a quick commerce sales history: lost sales, availability, forecast backtest, SKU calls.

    sales_file: a daily CSV (date, store, product, units; optional city, category, oos_hours,
    discount, holiday, activity) or FreshRetailNet-50K parquet. eval_file: the parquet eval
    week, if any. products_file: CSV with product, price, unit_cost, commission_rate for margins.
    Writes qcom_report.md and CSVs to the workspace.
    """
    p = _load(sales_file, eval_file, sample_series)
    out = run(p, products_file=products_file, test_days=test_days)
    return {"summary": out["summary"], "files": out["files"]}


def qcom_sku(product: str) -> dict:
    """The scorecard row for one SKU from the last qcom_analyse or qcom_demo run, with its call and reason."""
    p = workspace.path("qcom_sku_scorecard.csv")
    if not p.exists():
        raise FileNotFoundError("run qcom_analyse or qcom_demo first")
    card = pd.read_csv(p, dtype={"product": str})
    row = card[card["product"] == str(product)]
    if row.empty:
        return {"found": False, "known_products_sample": card["product"].head(10).tolist()}
    return {"found": True, **row.iloc[0].replace({np.nan: None}).to_dict()}


def qcom_where_lost(by: str = "store", top: int = 10) -> dict:
    """Dark stores or cities (by='store' or 'city') losing the most units to stockouts, from the last run."""
    if by not in ("store", "city"):
        raise ValueError("by must be 'store' or 'city'")
    p = workspace.path(f"qcom_availability_by_{by}.csv")
    if not p.exists():
        raise FileNotFoundError("run qcom_analyse or qcom_demo first")
    df = pd.read_csv(p).head(top)
    return {"by": by, "rows": df.round(4).to_dict("records"),
            "formula": "lost units = estimated demand - sales; in-stock rate = 1 - out-of-stock selling hours / (16 x days)"}


def qcom_brief(demo: bool = False, sales_file: str | None = None, stock_file: str | None = None,
                stock_level: str | None = None, lead_time: int | None = None, fill_rate: float | None = None,
                missing_stock_is_zero: bool | None = None) -> dict:
    """Today's reorders and the dark-store SKUs most likely to run out tomorrow, each with its reason.

    demo=True builds a fictional snack brand first. Otherwise it uses sales_file (date, store, product,
    units, oos_hours) and stock_file (item, location, on_hand, on_order), or the paths saved in brief.json.
    Items with unknown stock get no order and are listed in warnings; set missing_stock_is_zero only if the
    user confirms that their export leaves out items with no stock.
    """
    if demo:
        return brief.demo()
    return brief.build(sales_file, stock_file, stock_level, lead_time, fill_rate, missing_stock_is_zero)


def qcom_refill(demo: bool = False, hourly_file: str | None = None, at: int = 12, arrives_in: int = 2,
                list_share: float = 0.05, cover: float = 0.8, test: bool = False) -> dict:
    """Midday refill check: store x SKU pairs empty now or likely to run out by closing, and how much to send.

    hourly_file: CSV up to now with date, hour, store, product, units, and on_hand (units left at the end of the
    hour) or out_of_stock (0/1); at least 21 full days before today. at: hour of the check. arrives_in: hours until
    a refill is on the shelf. cover: how often the refill should last to closing. test=True also replays the last
    days of this file and compares the list with simple rules. demo=True uses fictional dark stores.
    Returns the first 50 rows of each list; the counts and the CSV in files cover all of them.
    """
    s = intraday.Settings(at, arrives_in, list_share=list_share, service=cover)
    if not demo and not hourly_file:
        raise ValueError("pass hourly_file, or demo=True")
    out = intraday.demo(s) if demo else intraday.build(hourly_file, s, test)
    return {**out, "empty_now": out["empty_now"][:50], "at_risk": out["at_risk"][:50]}


def pack() -> Pack:
    return Pack(name="quick-commerce",
                description="Daily brief, midday refill check, lost sales to stockouts, availability, demand forecast and SKU calls for dark stores",
                instructions=INSTRUCTIONS,
                tools=[qcom_brief, qcom_refill, qcom_demo, qcom_analyse, qcom_sku, qcom_where_lost])

