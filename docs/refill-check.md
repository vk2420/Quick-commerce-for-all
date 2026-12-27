# Midday refill check

For people who run dark stores and can still move stock today. At noon it lists
what is already empty, what is likely to run out by closing, and how much to send.

```bash
qcom refill --demo                          # fictional dark stores, no data needed
qcom refill hourly.csv                      # the last date in the file is today
qcom refill hourly.csv --at 13 --arrives-in 3 --cover 0.9
qcom refill hourly.csv --test               # would it have worked on your last days?
```

From Claude: "What will run out tonight?" calls `qcom_refill`.

## Your data

One hourly CSV with at least 21 full days before today, and today up to the check:

| column | required | meaning |
|---|---|---|
| `date`, `hour`, `store`, `product`, `units` | yes | `hour` is 0 to 23; 11 means 11:00 to 11:59 |
| `on_hand` | this or `out_of_stock` | units left at the end of the hour |
| `out_of_stock` | this or `on_hand` | 1 if the shelf was empty in that hour |
| `city`, `category`, `discount`, `holiday` | no | as in the daily file |

- With `on_hand` you get units to send. With only `out_of_stock` you get the shelf
  level to refill to, because the tool cannot know what is on the shelf.
- An hour with no row counts as no sales and keeps the stock last seen.
- A pair with no row for 7 days is treated as no longer sold.
- Dates like 05/06/2026 are refused until you say `--dates dmy` or `--dates mdy`.
- Unreadable, negative or repeated rows are counted under **Check before you act**.
- Selling hours are 6:00 to 22:00.

| option | meaning | default |
|---|---|---|
| `--at` | hour of the check; later hours today are never read | 12 |
| `--arrives-in` | hours until a refill is on the shelf | 2 |
| `--list-share` | length of the "likely to run out" list, as a share of pairs on the shelf | 0.05 |
| `--cover` | how often the refill should last to closing | 0.8 |

## How it works

1. **What is still to sell.** This morning's forecast (built on days before today,
   with stockout hours added back) x the share of the day left x
   `(sold + k) / (expected + k)`. "Expected" counts only the hours the SKU was on
   the shelf. `k` decides how far a busy morning moves the forecast, and is picked
   on your past days.
2. **Chance of running out.** A logistic regression refitted on your last 14 days.
   It looks at how often and how long the pair was empty in recent afternoons,
   whether it ran out yesterday, how the morning sold against the forecast, how much
   of the store is already empty, and stock left if you have it.
3. **The list.** Pairs on the shelf, ranked by chance³ x units still to sell after the
   refill lands. The power 3 was picked on the tuning weeks below. Pairs already empty
   are listed first, in full.
4. **How much.** Still to sell x a factor that would have covered your chosen share of past days,
   minus what is on the shelf.

## Does it beat a simple rule?

Replayed on [FreshRetailNet-50K](https://huggingface.co/datasets/Dingdong-Inc/FreshRetailNet-50K)
(CC BY 4.0; see [the data notes](quick-commerce.md#results-on-open-data)): 50,000 store x SKU
pairs, each day using only what was known at 12:00. The design was picked on days up to
25 June 2024. The last week, 26 June to 2 July, was scored after the design was fixed:

| list of the same length, 5% of pairs on the shelf | ran out by close | lost units it caught |
|---|---:|---:|
| **this check** | **56.5%** | **25.5%** |
| fastest sellers this morning | 38.4% | 20.2% |
| ran out yesterday afternoon, fastest this morning first | **57.5%** | 22.5% |
| afternoons out this week x sold this morning | 48.5% | 22.4% |
| last night's risk list | 45.4% | 17.7% |
| any pair on the shelf | 32.6% | 5% |

"Lost units" are estimated demand in empty hours from 14:00 to closing, when a refill
sent at noon could be on the shelf.

- It clearly beats refilling whatever sells fastest this morning.
- **It does not beat every rule on both measures.** "Ran out yesterday afternoon, fastest first" is
  right about as often (57.5% against 56.5%). The check catches more of the lost
  units: 25.5% against 22.5%, and it was ahead on 6 of the 7 days.
- In the two tuning weeks before, it was ahead of that rule on both: 66.1% against 64.8% and
  63.0% against 61.0% on being right, 27.0% against 24.8% and 26.5% against 23.0% on lost units.
  Those weeks helped pick the design, so trust the last week more.
- If you have no tool at all, that rule is a good one to use by hand.

**Look at the empty shelves first.** At noon 11% of pairs were already empty, 81% of those stayed
empty until closing, and they held 37% of the units lost after 14:00.

**The morning helps the ranking more than the forecast.** Using it cut the error on what
was still to sell only from 39.1% to 38.4%. On pairs that stayed in stock it did not
help at all (42.6% without, 43.0% with).

Repeat it with [scripts/refill_test.py](../scripts/refill_test.py). It takes about a minute and 8 GB of memory:

```bash
python scripts/refill_test.py train.parquet eval.parquet
```

## Are the amounts right?

Open data has no stock counts, so amounts can only be tested on the fictional stores, where true
demand is known. Over 7 days, refilling the same pairs (this check's list and the
empty ones):

| amount | units sent | lost after the refill | left at close |
|---|---:|---:|---:|
| no refill | 0 | 1,557 | 35 |
| send this morning's sales again | 1,983 | 277 | 738 |
| this check, 70% cover | 2,058 | 220 | 756 |
| **this check, 80% cover (default)** | 2,396 | 138 | 1,012 |
| this check, 90% cover | 2,881 | 70 | 1,429 |

For about the same leftovers, sending this morning's sales again does nearly as well, and on other
random seeds it was level. So the gain is in **which** pairs to refill. What cover adds is a
dial: turn it down for food that spoils tonight, up for what keeps.

The fictional stores also make the list look better than it will be: 85% right, against 57% on
real data. Trust `--test` on your own file over either.

## What it does not know

- shelf space, pack sizes, shelf life and what the warehouse has in stock (for the nightly truck, see [`qcom stores`](store-refill.md))
- refills already on the way: add them to `on_hand` in the last hour, or take them off the amount
- a restock that was going to happen anyway this afternoon
- whether a refill works: this was replayed on past data, not tried in a store
