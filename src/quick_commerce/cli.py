"""Command line: import, brief, refill, stores, demo, analyse, mcp."""

from __future__ import annotations

import argparse
import json
import sys

from . import __version__


def cmd_analyse(args) -> None:
    from . import data
    from .pack import _load, run
    if args.cmd == "demo":
        p, truth = data.synthetic(seed=args.seed)
        out = run(p, truth, title="Quick commerce demo: fictional snack brand")
    else:
        out = run(_load(args.sales, args.eval, args.sample), products_file=args.products, test_days=args.test_days)
    if args.json:
        print(json.dumps(out["summary"], indent=2, default=float))
    else:
        print(out["report_markdown"])
        print("Files:", *out["files"], sep="\n  ")


def cmd_brief(args) -> None:
    from . import brief
    if args.demo:
        out = brief.demo()
    else:
        out = brief.build(args.sales, args.stock, args.stock_level, args.lead_time, args.fill_rate,
                          args.missing_stock_is_zero or None, args.order_every, args.safety_days, args.products,
                          args.open_orders)
    if args.json:
        print(json.dumps({k: v for k, v in out.items() if k != "report_markdown"}, indent=2, default=str))
    else:
        print(out["report_markdown"])
        print("\nSaved:", ", ".join(out["files"]), file=sys.stderr)


def cmd_import(args) -> None:
    from . import brief, importer
    if args.template:
        print(json.dumps(importer.TEMPLATE, indent=2))
        return
    if not args.files:
        raise ValueError("name at least one file, or use --template for a mapping file to fill in")
    out = brief.import_files(args.files, args.app, args.mapping, args.sku_map, args.dates, args.repeats, args.missing_days)
    if args.json:
        print(json.dumps({k: v for k, v in out.items() if k != "report_markdown"}, indent=2, default=str))
    else:
        print(out["report_markdown"])
        print("\nSaved:", ", ".join(out["files"]), file=sys.stderr)


def cmd_refill(args) -> None:
    from . import intraday
    s = intraday.Settings(args.at, args.arrives_in, list_share=args.list_share, service=args.cover)
    if not args.demo and not args.hourly:
        raise ValueError("pass an hourly export (date, hour, store, product, units, on_hand), or run `qcom refill --demo`")
    out = intraday.demo(s) if args.demo else intraday.build(args.hourly, s, args.test, args.dates)
    if args.json:
        print(json.dumps({k: v for k, v in out.items() if k != "report_markdown"}, indent=2, default=str))
    else:
        print(out["report_markdown"])
        print("\nSaved:", ", ".join(out["files"]), file=sys.stderr)


def cmd_stores(args) -> None:
    from . import dispatch
    s = dispatch.Settings(args.arrives_in, args.every, args.fill_rate, args.cover_days)
    if not args.demo and not (args.sales and args.stock and args.warehouse):
        raise ValueError("pass a daily sales CSV with --stock and --warehouse, or run `qcom stores --demo`")
    out = dispatch.demo(s) if args.demo else dispatch.build(args.sales, args.stock, args.warehouse, s, args.products, args.limits,
                                                            args.missing_stock_is_zero, args.test)
    if args.json:
        print(json.dumps({k: v for k, v in out.items() if k != "report_markdown"}, indent=2, default=str))
    else:
        print(out["report_markdown"])
        print("\nSaved:", ", ".join(out["files"]), file=sys.stderr)


def cmd_mcp(args) -> None:
    from .mcp_server import main as serve
    serve()


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="qcom", description="Stockouts, demand, reorders and SKU calls for dark-store brands")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("import", help="clean sales and stock exports from one or more apps, for the brief to use")
    s.add_argument("files", nargs="*", help="CSV or Excel exports; Blinkit, Zepto and Instamart columns are recognised")
    s.add_argument("--app", help="name of the app, for exports that are not recognised")
    s.add_argument("--mapping", help="JSON file that names the columns of any other export")
    s.add_argument("--template", action="store_true", help="print a mapping file to fill in")
    s.add_argument("--sku-map", dest="sku_map", help="CSV with app, app_sku, product: one name per product across apps")
    s.add_argument("--dates", choices=["dmy", "mdy"], help="day or month first, if the file does not settle it")
    s.add_argument("--repeats", choices=["auto", "sum", "drop"], default="auto", help="what identical rows mean")
    s.add_argument("--missing-days", dest="missing_days", choices=["auto", "zero", "not-listed"], default="auto",
                   help="what a day without a row means (auto: zero sales if the file never shows a zero)")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_import)

    s = sub.add_parser("brief", help="one page for today: orders, stockout risks and what changed, with reasons")
    s.add_argument("sales", nargs="?", help="daily sales CSV with date, store, product, units, oos_hours")
    s.add_argument("--demo", action="store_true", help="build a fictional brand first (no data needed)")
    s.add_argument("--stock", help="CSV with item, location, on_hand, on_order")
    s.add_argument("--stock-level", dest="stock_level", choices=["store", "city"], help="what 'location' in --stock is")
    s.add_argument("--missing-stock-is-zero", dest="missing_stock_is_zero", action="store_true",
                   help="items with no row in --stock have none left (default: stock unknown, no order)")
    s.add_argument("--lead-time", dest="lead_time", type=int, help="days from order to stock (default 3)")
    s.add_argument("--order-every", dest="order_every", type=int, help="days between orders (default 7)")
    s.add_argument("--safety-days", dest="safety_days", type=float, help="extra days of stock (default: learnt from your past)")
    s.add_argument("--products", help="CSV with product and any of lead_time, case_pack, moq, shelf_life_days, unit_cost")
    s.add_argument("--open-orders", dest="open_orders", help="CSV with item, location, qty: orders already on the way")
    s.add_argument("--fill-rate", dest="fill_rate", type=float, help="target fill rate for reorders (default 0.95)")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_brief)

    s = sub.add_parser("refill", help="midday check: what will run out by tonight and how much to send")
    s.add_argument("hourly", nargs="?", help="hourly CSV up to now: date, hour, store, product, units, on_hand (or out_of_stock)")
    s.add_argument("--demo", action="store_true", help="use fictional dark stores (no data needed)")
    s.add_argument("--at", type=int, default=12, help="hour of the check; later hours today are ignored (default 12)")
    s.add_argument("--arrives-in", dest="arrives_in", type=int, default=2, help="hours until a refill is on the shelf (default 2)")
    s.add_argument("--list-share", dest="list_share", type=float, default=0.05, help="length of the list as a share of pairs (default 0.05)")
    s.add_argument("--cover", type=float, default=0.8, help="how often the refill should last to closing (default 0.8)")
    s.add_argument("--dates", choices=["dmy", "mdy"], help="which comes first in dates like 05/06/2026")
    s.add_argument("--test", action="store_true", help="also replay your own last days and compare with simple rules")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_refill)

    s = sub.add_parser("stores", help="next truck: what to send from the warehouse to each store, and who goes short")
    s.add_argument("sales", nargs="?", help="daily sales CSV up to yesterday: date, store, product, units, oos_hours")
    s.add_argument("--demo", action="store_true", help="use fictional dark stores and a warehouse (no data needed)")
    s.add_argument("--stock", help="CSV with item, location (the store), on_hand, on_order (already on a truck)")
    s.add_argument("--warehouse", help="CSV with item, on_hand; add city if each city has its own warehouse")
    s.add_argument("--products", help="CSV with product and any of case_pack, shelf_life_days")
    s.add_argument("--limits", help="CSV with store, max_units: the most the truck can bring to each store")
    s.add_argument("--arrives-in", dest="arrives_in", type=int, default=1, help="days until the truck lands (default 1: before opening tomorrow)")
    s.add_argument("--every", type=int, default=1, help="days between trucks (default 1)")
    s.add_argument("--fill-rate", dest="fill_rate", type=float, default=0.95, help="share of units to serve when the warehouse has enough (default 0.95)")
    s.add_argument("--cover-days", dest="cover_days", type=float, help="days of stock to fill each store to (default: learnt from your past)")
    s.add_argument("--missing-stock-is-zero", dest="missing_stock_is_zero", action="store_true",
                   help="items with no row in --stock have none left (default: stock unknown, nothing sent)")
    s.add_argument("--test", action="store_true", help="also replay your own last week and compare with simple rules")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_stores)

    s = sub.add_parser("demo", help="full analysis of a fictional snack brand with hidden true demand")
    s.add_argument("--seed", type=int, default=11)
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_analyse)

    s = sub.add_parser("analyse", help="analyse a daily sales CSV or FreshRetailNet-50K parquet")
    s.add_argument("sales", help="CSV with date, store, product, units (+ optional oos_hours, discount, ...) or .parquet")
    s.add_argument("--eval", help="FreshRetailNet eval.parquet, appended as the last week")
    s.add_argument("--products", help="CSV with product, price, unit_cost, commission_rate for margins")
    s.add_argument("--sample", type=int, help="keep a random sample of this many store x product series")
    s.add_argument("--test-days", dest="test_days", type=int, default=7)
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_analyse)

    sub.add_parser("mcp", help="start the MCP server on stdio").set_defaults(fn=cmd_mcp)

    args = p.parse_args(argv)
    try:
        args.fn(args)
    except (FileNotFoundError, ValueError) as e:
        print(e, file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
