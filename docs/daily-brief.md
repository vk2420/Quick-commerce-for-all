# Daily brief

One command, one page, two answers. Each line says which numbers produced it,
so you can disagree with a reason instead of a black box.

```bash
qcom brief --demo                               # fictional brand, no data needed
qcom brief sales.csv --stock stock.csv --stock-level city --lead-time 3
```

Or from Claude: "Give me today's brief" calls the `daily_brief` tool.

| section | question | needs |
|---|---|---|
| 1. Reorders | what do I order today, and how much? | the sales file and a stock file (item, location, on_hand, on_order) |
| 2. Stockout risks | which dark-store SKUs will run out tomorrow? | daily sales per store and SKU with `oos_hours` |

Unknown stock is not zero stock: a SKU that is missing from the stock file, or has a blank, negative or duplicate
row, gets no order and is named under **Check before you act**. If your export leaves out items with no stock, add
`--missing-stock-is-zero`.

Without a stock file the reorders section is skipped and the page says so. To run it daily as just `qcom brief`,
save the paths in `~/.quick-commerce/brief.json`:

```json
{"sales": "/path/sales.csv", "stock": "/path/stock.csv", "stock_level": "city", "lead_time": 3, "fill_rate": 0.95}
```

Order sizes come from min-max formulas that are not tuned on your past data yet, with one lead time for every SKU.
Check them against your own judgement before you send a purchase order.

## How each reason is built

- **Reorders.** Days of cover, the reorder point and what it protects (lead
  time and fill rate), and the order-up-to level. Demand here is sales **plus
  the demand lost while the shelf was empty**, so a SKU that sold little
  because it ran out is not under-ordered again. Ordering on raw sales is the
  quiet loop that keeps fast sellers short.
- **Stockout risks.** The 5% of store x SKU pairs most likely to lose sales
  tomorrow, ranked by the chance they run out (from the site's own last 28
  days) times the units they lose if they do. On open dark-store data, 73% of
  listed pairs ran out the next day, against 49% for any pair (see
  [quick-commerce.md](quick-commerce.md)). For each one: on a day a store runs
  out, units sold equal what was put on the shelf, so the median of those days
  is the refill the store actually gets. The brief compares it with the demand
  reached on 1 day in 10 and suggests the refill that closes the gap.

## What we took from Blinkit and Walmart

Using only public sources, we kept the ideas that fit an open, explainable tool.

- **Plan on true demand, and measure availability per dark store and SKU.** Quick commerce operators such as Blinkit
  are moving to an inventory-led model and expect better "availability, fill rates" from it
  ([YourStory, Jul 2025](https://yourstory.com/2025/07/blinkit-eyes-margin-shifts-inventory-model-sight-3000-dark-stores)).
  Reorders and refills here run on recovered demand, not on sales.
- **"The AI makes recommendations, the associate is ultimately in charge"**
  ([Walmart Global Tech](https://tech.walmart.com/content/walmart-global-tech/en_us/blog/post/walmarts-ai-powered-inventory-system-brightens-the-holidays.html)).
  Every line has a "because", and `check_answer` finds numbers no tool returned.
