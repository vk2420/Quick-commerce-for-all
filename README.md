# Quick commerce agents

[![test](https://github.com/vk2420/Quick-commerce-for-all/actions/workflows/test.yml/badge.svg)](https://github.com/vk2420/Quick-commerce-for-all/actions/workflows/test.yml)
[![repo hygiene](https://github.com/vk2420/Quick-commerce-for-all/actions/workflows/hygiene.yml/badge.svg)](https://github.com/vk2420/Quick-commerce-for-all/actions/workflows/hygiene.yml)

For people who run dark stores. Give it your sales and stock, and it tells you
what will run out tonight and how much to send, which SKUs will run out
tomorrow, what stockouts cost you and what to reorder. Use it from the command
line, or plug it into Claude or any MCP client and ask.

Brands that sell through dark stores (Blinkit, Zepto, Swiggy Instamart and the
like) can use everything except the midday refill check, which needs hourly
store data.

The rule that holds it together: **an assistant can explain a number or
challenge it. It never makes one up.** Every number comes from code you can
read and test, and carries the reason behind it.

> Status: early (v0.1). Tested on open data from 898 dark stores and on
> fictional data, not yet on a real owner's own export or in a live store. No company data is
> included in this repository.

## Try it in 60 seconds

You need [uv](https://docs.astral.sh/uv/). No account, API key or data of your own.

```bash
uv tool install git+https://github.com/vk2420/Quick-commerce-for-all
qcom refill --demo      # noon: what runs out tonight, and how much to send
qcom brief --demo       # morning: what to reorder, and what runs out tomorrow
```

Each builds fictional data and prints one page. From the refill check:

```
| DS-001 | SNK-012 | send 16 | 95% | sold 11.0 by 12:00 against 6.2 expected; ran out on 6 of the last 7
            afternoons, including yesterday; 8 left; about 19.0 still to sell by 22:00 |
```

From the brief:

```
- Reorders: 18 lines, 6,701 units; 18 have less cover than the 3-day lead time.
- Stockout risks: 52 store-SKUs most likely to lose sales tomorrow (top 5%); 1,046 units (5% of demand) lost this week.

| SNK-013 | Lakeside | 682 | stock + on order 71 = 1.2 days of cover at 57.9 a day (stockout hours added back),
            at or below the reorder point 171 that covers the 3-day lead time at 95% fill; order up to 753 |
```

## What it answers

| question | command | how it works |
|---|---|---|
| What will run out by tonight, and how much do I send? | `qcom refill` | [docs/refill-check.md](docs/refill-check.md) |
| What do I act on today? | `qcom brief` | [docs/daily-brief.md](docs/daily-brief.md) |
| How many sales did stockouts cost me, and where? | `qcom analyse` | [docs/quick-commerce.md](docs/quick-commerce.md) |
| Which store and SKU pairs will run out tomorrow? | `qcom brief`, `qcom analyse` | same page |
| How much will each store sell tomorrow? | `qcom analyse` | same page |
| Which SKUs do I keep, fix or grow? | `qcom analyse` | same page |

There is no "cut this SKU" call. On open data, most SKUs that a slow-seller rule
flagged grew the next month.

## Your own data

```bash
qcom refill hourly.csv --test
qcom analyse sales.csv --products products.csv
qcom brief sales.csv --stock stock.csv --stock-level city --lead-time 3
```

| file | columns |
|---|---|
| hourly (for the refill check) | `date`, `hour`, `store`, `product`, `units`, and `on_hand` or `out_of_stock`; at least 21 full days before today |
| sales, daily | `date`, `store`, `product`, `units`; optional `city`, `category`, `oos_hours`, `discount`, `holiday`, `activity` |
| stock (for reorders) | `item`, `location`, `on_hand`, `on_order` |
| products (for margins) | `product`, `price`, `unit_cost`, `commission_rate` |

`oos_hours` is the number of selling hours the SKU was out of stock that day.
Without it, lost sales cannot be measured.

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
| midday refill list, 5% of pairs: how many ran out by closing | 38% (fastest sellers this morning); 57.5% (ran out yesterday afternoon, fastest first) | 56.5% |
| midday refill list: share of the evening's lost units it caught | 20.2%; 22.5% (same two rules) | 25.5% |

Errors are WAPE: total absolute error divided by total units. One SKU's next day
in one store is hard for any model, so plan on store totals. The refill list is
right about as often as the best simple rule and catches more of the lost units.
Refill amounts could only be tested on fictional data.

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

Then ask "What will run out tonight, on demo data?", "Give me today's brief on demo data", "Where am I losing the most
sales?" or "Why is SNK-004 marked fix availability?"

| tool | what it does |
|---|---|
| `qcom_brief` | today's reorders and tomorrow's stockout risks, each with its reason |
| `qcom_refill` | what is empty now, what will run out by tonight, how much to send |
| `qcom_analyse` | lost sales, availability, forecast test and SKU calls, with receipts |
| `qcom_sku` | one SKU's numbers, call and reason |
| `qcom_where_lost` | the dark stores or cities losing the most units |
| `qcom_demo` | the full analysis on a fictional brand, graded against its hidden true demand |
| `check_answer` | finds numbers, dates and ids in a draft answer that no tool returned ([docs/guardrails.md](docs/guardrails.md)) |

## Commands

```
qcom refill [HOURLY.csv] [--demo] [--at 12] [--arrives-in 2] [--cover 0.8] [--list-share 0.05]
            [--test] [--json]
qcom brief [SALES.csv] [--demo] [--stock STOCK.csv] [--stock-level store|city]
           [--lead-time 3] [--fill-rate 0.95] [--missing-stock-is-zero] [--json]
qcom demo [--seed 11] [--json]
qcom analyse SALES.csv [--products P.csv] [--test-days 7] [--json]
qcom analyse train.parquet --eval eval.parquet [--sample N]    # FreshRetailNet-50K
qcom mcp                                                       # MCP server (stdio)
```

## Roadmap

- [x] Lost sales, availability, stockout risk list, store forecast, SKU calls
- [x] Daily brief with reorders on recovered demand
- [x] Check a draft answer against the tool results
- [x] Midday refill check: what runs out tonight, and how much to send
- [ ] Reorders tuned on past data per brand; today they use untuned min-max formulas
- [ ] Purchase orders per platform warehouse: lead times, MOQ, case packs
- [ ] Ready-made mappings for platform sales exports
- [ ] A test on a real store's or brand's data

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
