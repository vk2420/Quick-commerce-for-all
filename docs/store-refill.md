# Warehouse to store refill plan

For owners who fill several dark stores from one warehouse. It decides what goes on the next truck
to each store and, when the warehouse is short of a SKU, which stores go without.

```bash
qcom stores --demo                                                  # fictional stores, no data needed
qcom stores sales.csv --stock stock.csv --warehouse warehouse.csv
qcom stores sales.csv --stock stock.csv --warehouse warehouse.csv --products products.csv --limits limits.csv --every 2
qcom stores sales.csv --stock stock.csv --warehouse warehouse.csv --test     # would it have worked last week?
```

From Claude: "What do I send to each store tonight?" calls `qcom_stores`.

## The rule

> Each case goes to the store that would run out of that SKU first, until every store has enough
> days of stock or the warehouse has none left.

- **Days of stock** = (on hand + already on a truck) / mean daily demand of the last 14 days. If the sales file has
  `oos_hours`, demand lost while the shelf was empty is added back.
- **Enough** is learnt from your own last trucks: the fewest days of cover that would have served 95% of units
  (`--fill-rate`). `--cover-days` sets it by hand.
- Whole cases only. Nothing is sent that would sell after 70% of `shelf_life_days`.
- With `--limits`, a full truck stops taking units, and the emptiest shelves get on first.

## Your data

| file | columns |
|---|---|
| sales, up to yesterday | `date`, `store`, `product`, `units`; optional `city`, `oos_hours` |
| `--stock` | `item`, `location` (the store name), `on_hand`, `on_order` (already on a truck) |
| `--warehouse` | `item`, `on_hand`; add `city` if each city has its own warehouse |
| `--products`, optional | `product`, and any of `case_pack`, `shelf_life_days` |
| `--limits`, optional | `store`, `max_units` per truck |

A store with unknown stock is not treated as empty: it gets nothing and is named under **Check before you load**.
If your export leaves out items with no stock, say so with `--missing-stock-is-zero`.

You get one page, and three files: `store_refill.csv` (what to load, sorted by store), `store_refill_all.csv` (every
line, also those that get nothing, with the reason) and `warehouse_short.csv` (what to buy or chase from suppliers).

## Does it beat a simple rule?

One truck a night for a week, replayed on [FreshRetailNet-50K](https://huggingface.co/datasets/Dingdong-Inc/FreshRetailNet-50K)
(50,000 store x SKU pairs, one warehouse per city). Each night used only the days before it. The rule was picked on
earlier weeks; 26 June to 2 July 2024 was scored after it was fixed. "Left" is stock in the stores at closing, in days
of demand. The table serves sales as recorded, so no estimate of ours is in the demand.

| rule | warehouse gets 70% of demand: served | left | gets 90%: served | left |
|---|---:|---:|---:|---:|
| **this plan** | **85.1%** | **0.42** | **94.8%** | **0.57** |
| same days of cover, every store cut by the same percentage | 85.0% | 0.42 | 94.8% | 0.57 |
| replace what each store sold yesterday | 84.9% | 0.62 | 95.5% | 1.02 |
| split the warehouse by share of last week's sales | 84.5% | 0.68 | 94.7% | 1.17 |
| fill the biggest stores first, to the same days of cover | 80.8% | 0.53 | 93.0% | 0.60 |

Three made-up brands with hidden true demand, warehouse at 70%:

| rule | served | left |
|---|---:|---:|
| **this plan** | **87.5 to 89.5%** | **0.53 to 0.62** |
| every store cut by the same percentage | 87.1 to 89.2% | 0.55 to 0.63 |
| replace what each store sold yesterday | 84.8 to 87.2% | 0.76 to 0.85 |
| split by share of last week's sales | 84.3 to 86.7% | 0.79 to 0.89 |
| biggest stores first | 83.2 to 85.2% | 0.63 to 0.72 |

How to read this:

- **Do not fill the biggest stores first.** It is the one clearly bad habit: about 4 points fewer units served when the
  warehouse is short, from more leftover stock.
- **Which fair way you share matters little.** Cutting every store by the same percentage is within 0.1 points on the
  open data and 0.5 on the made-up brands. If you do that today, the gain is the arithmetic, not a better rule.
- **The gain over "replace what sold" is less stock in the stores.** That rule served 95.5% against 94.8% with the
  warehouse at 90%, but left nearly twice the stock. Let the plan hold more (`--cover-days 2.5`) and it serves 98.5%
  with 1.34 days left, against 98.2% with 1.79.
- **With enough stock (110%) there is nothing to share out**, so every rule that fills to the same level ties. The two
  rules based on past sales then serve about 2 points more by pushing out more than twice the stock.
- The two "same days of cover" rules borrow the cover this plan learns. By hand you would have to guess it.
- Cleverer versions, ranking each case by its chance of selling and a weekday forecast, were tried on an earlier week.
  At equal stock the first was within about 0.3 points and the second was worse, so the simple rule stays.

Repeat it with [scripts/dispatch_rules.py](../scripts/dispatch_rules.py):

```bash
python scripts/dispatch_rules.py train.parquet eval.parquet      # about 1 minute, 8 GB of memory
python scripts/dispatch_rules.py                                 # the made-up brands
```

## What it does not know

- Open data has no stock counts, warehouse stock or trucks. The starting stock and the warehouse deliveries in the test
  are made up, the same for every rule, and it sends loose units with no truck limit. Case packs and limits are
  covered by unit tests, not by the comparison.
- It has not been tried in a live store. Run `--test` on your own file first.
- Every unit counts the same: it does not favour high-margin SKUs or stores where a stockout costs more.
- Shelf space, festivals and planned promotions. Check those lines by hand.
- It does not move stock from one store to another.
