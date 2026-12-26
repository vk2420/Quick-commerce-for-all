# Quick commerce agents

[![test](https://github.com/vk2420/Quick-commerce-for-all/actions/workflows/test.yml/badge.svg)](https://github.com/vk2420/Quick-commerce-for-all/actions/workflows/test.yml)
[![repo hygiene](https://github.com/vk2420/Quick-commerce-for-all/actions/workflows/hygiene.yml/badge.svg)](https://github.com/vk2420/Quick-commerce-for-all/actions/workflows/hygiene.yml)

For founders whose brand sells through dark stores (Blinkit, Zepto, Swiggy
Instamart and the like). Give it your daily sales and it tells you what
stockouts cost you, which SKUs will run out tomorrow, what to reorder today and
which SKUs need attention. Use it from the command line, or plug it into Claude
or any MCP client and ask.

The rule that holds it together: **an assistant can explain a number or
challenge it. It never makes one up.** Every number comes from code you can
read and test, and carries the reason behind it.

> Status: early (v0.2). Tested on open data from 898 dark stores and on a
> fictional brand, not yet on an Indian brand's own export. No company data is
> included in this repository.

## Try it in 60 seconds

You need [uv](https://docs.astral.sh/uv/). No account, API key or data of your own.

```bash
uv tool install git+https://github.com/vk2420/Quick-commerce-for-all
qcom brief --demo
```

That builds a fictional snack brand and prints one page:

```
- Orders: 92 lines, 10,014 units, to 4 locations; 25 will run out before today's order can arrive.
- Stockout risks: 52 store-SKUs most likely to lose sales tomorrow (top 5%); 1,046 units (5% of demand) lost this week.
- This week: of 160 SKU-cities, 3 sold clearly more than usual and 3 clearly less.

| SNK-013 | Lakeside | 634 | 71 on hand + 0 on order = 1.1 days at 64.1 a day; it must last 11.0 days
            (3 to arrive + 7 until the next order arrives + 1.0 safety) |
```

## What it answers

| question | command | how it works |
|---|---|---|
| What do I act on today? | `qcom brief` | [docs/daily-brief.md](docs/daily-brief.md) |
| How much do I send to each app and city? | `qcom brief` | [docs/orders.md](docs/orders.md) |
| Can it read my Blinkit, Zepto or Instamart export? | `qcom import` | [docs/your-data.md](docs/your-data.md) |
| How many sales did stockouts cost me, and where? | `qcom analyse` | [docs/quick-commerce.md](docs/quick-commerce.md) |
| Which store and SKU pairs will run out tomorrow? | `qcom brief`, `qcom analyse` | same page |
| How much will each store sell tomorrow? | `qcom analyse` | same page |
| Which SKUs do I keep, fix or grow? | `qcom analyse` | same page |

There is no "cut this SKU" call. On open data, most SKUs that a slow-seller rule
flagged grew the next month.

## Your own data

```bash
qcom import blinkit_sales.csv zepto_sales.csv blinkit_inventory.csv   # says what it cleaned, guessed or left out
qcom brief --lead-time 5 --products products.csv
```

Blinkit, Zepto and Instamart files are recognised by their column names. Those names come from public code, and no real
export has been tried yet, so check the total against the app's dashboard. Any other file works with these columns, or
with a mapping file ([docs/your-data.md](docs/your-data.md)):

| file | columns |
|---|---|
| sales | `date`, `store` or `city`, `product`, `units`; optional `category`, `oos_hours`, `discount`, `holiday`, `activity` |
| stock (for reorders) | `item`, `location`, `on_hand`, `on_order` |
| products (optional) | `product`; for margins `price`, `unit_cost`, `commission_rate`; for orders `lead_time`, `case_pack`, `moq`, `shelf_life_days` |

`oos_hours` is the number of selling hours the SKU was out of stock that day.
Most app exports do not have it. Then lost sales are reported as not measured,
never as zero, and orders and weekly changes still work.

Everything runs on your laptop and is written to `~/.quick-commerce/` (or the
folder in `QCOM_HOME`). Nothing is sent anywhere unless your MCP client sends
tool output to its own model.

## How good is it?

Tested on [FreshRetailNet-50K](https://arxiv.org/abs/2505.16319): 50,000 SKU x
store series from 898 front warehouses, with hourly stock status. The files are
not included here. Details and limits are in [docs/quick-commerce.md](docs/quick-commerce.md).

| check | simple rule | this tool |
|---|---|---|
| a day's demand, on 20,000 stocked days with the evening hidden | 26.8% error, 26.8% too low (sales as they were) | 16.4% error, 0.2% too low |
| tomorrow's sales per store, all SKUs | 13.4% error (last 7 days' average) | 8.6% error |
| tomorrow's sales per SKU and store | 34.6% error (last 7 days' average) | 32.3% error; a boosted-trees model reached 30.5% |
| stockout risk list, 5% of pairs: how many ran out the next day | 69% (ran out yesterday, biggest sellers first) | 73% |

Errors are WAPE: total absolute error divided by total units. One SKU's next day
in one store is hard for any model, so plan on store totals.

## Use it from Claude (MCP)

Add this to `claude_desktop_config.json`, or the equivalent for your client:

```json
{
  "mcpServers": {
    "quick-commerce-agents": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/vk2420/Quick-commerce-for-all", "qcom-mcp"]
    }
  }
}
```

For Claude Code: `claude mcp add quick-commerce-agents -- uvx --from git+https://github.com/vk2420/Quick-commerce-for-all qcom-mcp`

Then ask "Give me today's brief on demo data", "Where am I losing the most
sales?" or "Why is SNK-004 marked fix availability?"

| tool | what it does |
|---|---|
| `qcom_import` | cleans app exports and lists every repair, guess and dropped row |
| `qcom_brief` | today's orders, tomorrow's stockout risks and what changed this week, each with its reason |
| `qcom_analyse` | lost sales, availability, forecast test and SKU calls, with receipts |
| `qcom_sku` | one SKU's numbers, call and reason |
| `qcom_where_lost` | the dark stores or cities losing the most units |
| `qcom_demo` | the full analysis on a fictional brand, graded against its hidden true demand |
| `check_answer` | finds numbers, dates and ids in a draft answer that no tool returned ([docs/guardrails.md](docs/guardrails.md)) |

## Commands

```
qcom import FILE... [--app NAME] [--mapping M.json] [--sku-map MAP.csv] [--dates dmy|mdy]
            [--repeats auto|sum|drop] [--missing-days auto|zero|not-listed] [--json]
qcom import --template                                         # a mapping file to fill in
qcom brief [SALES.csv] [--demo] [--stock STOCK.csv] [--stock-level store|city] [--products P.csv]
           [--lead-time 3] [--order-every 7] [--safety-days N] [--open-orders O.csv]
           [--fill-rate 0.95] [--missing-stock-is-zero] [--json]
qcom demo [--seed 11] [--json]
qcom analyse SALES.csv [--products P.csv] [--test-days 7] [--json]
qcom analyse train.parquet --eval eval.parquet [--sample N]    # FreshRetailNet-50K
qcom mcp                                                       # MCP server (stdio)
```

## Roadmap

- [x] Lost sales, availability, stockout risk list, store forecast, SKU calls
- [x] Daily brief with reorders on recovered demand
- [x] Check a draft answer against the tool results
- [x] Purchase orders per app and city: lead time, MOQ, case packs, shelf life, safety learnt from your past
- [x] Import for app exports, with a report of everything it changed
- [ ] Mappings confirmed on real exports
- [ ] Festivals and planned promotions in the order quantity
- [ ] A test on a real brand's data

## Where this came from

This started as the quick commerce pack of
[Supply-chain-system](https://github.com/vk2420/Supply-chain-system), which now
covers warehouses: labour planning, team sizing, replenishment and cost to serve.
The two install separately. If you want both sets of tools in one MCP server:

```bash
uv tool install git+https://github.com/vk2420/Supply-chain-system --with git+https://github.com/vk2420/Quick-commerce-for-all
```

The commits before v0.1 were carried over from that repository with only the
files that moved, so they show how each file evolved but do not run on their own.

## Contributing

Ideas and pull requests are welcome. Start with [CONTRIBUTING.md](CONTRIBUTING.md).

## License

MIT
