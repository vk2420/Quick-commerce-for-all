# Purchase orders

`qcom brief` decides how much to order today for each SKU and location, and writes `purchase_orders.csv`, sorted so
that each location is one purchase order. For app exports a location is app and city, for example `Zepto Mumbai`.

## The rule

The stock must last until the *next* order arrives:

```
target = daily demand x (lead time + days between orders + safety days)
order  = target - (on hand + on order)
```

- **Daily demand** is the mean of the last 14 listed days. If the sales file has `oos_hours`, demand lost while the
  shelf was empty is added back first.
- **Safety days** are learnt from your own past: the rule is replayed over your last four weeks and the smallest
  number that serves the target share of units (95% by default) is used, but never less than 1 day. With under 8 weeks
  of sales or so, it falls back to 22% of lead time + days between orders. `--safety-days` overrides it.
- **Whole cases and minimum order.** The order is rounded up to `case_pack` and raised to `moq`. A minimum order never
  creates an order that was not needed.
- **Shelf life.** Nothing is ordered that would sell after 70% of `shelf_life_days` has passed. If even the smallest
  allowed order would, the line is held and named in the warnings. The 70% follows from the rule that a shopper must
  get at least 30% of shelf life, as [described for Blinkit](https://stockarea.io/blog/how-to-supply-blinkit-zepto-instamart)
  (a secondary source: check your app's current terms).

```bash
qcom brief --lead-time 5 --order-every 7 --products products.csv --open-orders open.csv
```

`products.csv`: `product`, plus any of `lead_time`, `case_pack`, `moq`, `shelf_life_days`, `unit_cost`. We found no
published lead times or minimum orders for the apps, so these are yours to fill in. `open.csv`: `item`, `location`,
`qty` already on the way. Without it, an order you placed yesterday is suggested again.

## Does it beat a simple rule?

We compared rules that order once a week with a 5-day lead time. Each has one knob, how much safety. The knob was tuned
to serve 95% of units on days 34 to 62, frozen, and used once on days 62 to 97
([scripts/order_rules.py](../scripts/order_rules.py)). Each order saw only the days before it.

**FreshRetailNet-50K**, 3,041 SKU x city pairs:

| rule | units served | stock, days of demand | pairs served 95% |
|---|---:|---:|---:|
| days of cover on plain sales | 97.6% | 8.9 | 86% |
| **days of cover on recovered demand (used here)** | **95.2%** | **5.3** | **68%** |
| safety by each SKU's own spread | 94.7% | 5.6 | 74% |

**Three made-up brands with hidden true demand**, about 160 pairs each:

| rule | units served | stock, days of demand |
|---|---:|---:|
| days of cover on plain sales | 95.3 to 96.6% | 3.2 to 3.3 |
| days of cover on recovered demand | 95.6 to 96.6% | 3.2 to 3.3 |
| the same with at least 1 safety day (used here) | 97.3 to 98.7% | 3.7 to 3.9 |

How to read this:

- On FreshRetailNet the rule holds less stock and lands closer to its goal, because plain sales needed 11 safety days to
  make up for what stockouts hide. But the "true" demand there is our own estimate, which favours a rule fed with the same
  estimate. On the made-up brands, where the truth is independent, **the two rules tie**. So we do not claim a stock saving.
- What clearly matters is learning the safety from the past instead of guessing it. On the made-up brands our untuned
  default held about 2 days more stock than needed.
- The cleverer formula, safety from each SKU's own spread, was no better, so the simple one stays.
- 95% of units is not 95% for every SKU. Slow sellers do worse. Raise `--fill-rate` if they matter to you.

## What it does not know

- It assumes orders arrive on time and in full. If your fill rate at the app's warehouse is lower, add safety days.
- Stock you hold yourself is not checked. If you cannot supply every line, start with the urgent ones.
  If you run the stores yourself, [`qcom stores`](store-refill.md) shares out what the warehouse has.
- Festivals and planned promotions are not in the daily demand. Raise those lines by hand.
- The platform raises the actual purchase order. Use this file to check it or to ask for a different one.
