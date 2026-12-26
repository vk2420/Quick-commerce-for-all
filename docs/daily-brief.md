# Daily brief

One command, one page, three answers. Each line says which numbers produced it,
so you can disagree with a reason instead of a black box.

```bash
qcom brief --demo                               # fictional brand, no data needed
qcom import sales_export.csv stock_export.csv   # once per new export, see your-data.md
qcom brief --lead-time 3
```

Or from Claude: "Give me today's brief" calls the `qcom_brief` tool.

| section | question | needs |
|---|---|---|
| 1. Orders | what do I order today, and how much? | the sales file and a stock file (item, location, on_hand, on_order) |
| 2. Stockout risks | which dark-store SKUs will run out tomorrow? | daily sales per store and SKU with `oos_hours` |
| 3. What changed | which SKUs sold clearly more or less than usual this week? | five weeks of sales |

Unknown stock is not zero stock: a SKU that is missing from the stock file, or has a blank, negative or duplicate
row, gets no order and is named under **Check before you act**. If your export leaves out items with no stock, add
`--missing-stock-is-zero`.

Without a stock file, or without `oos_hours`, the section that needs it is skipped and the page says why. `qcom import`
saves the paths in `~/.quick-commerce/brief.json`, where you can also keep your settings:

```json
{"sales": "/path/sales.csv", "stock": "/path/stock.csv", "lead_time": 3, "order_every": 7, "fill_rate": 0.95,
 "products": "/path/products.csv", "open_orders": "/path/open.csv"}
```

The saved settings are used only with the saved sales file. If you name another file, name its stock file too.

## How each reason is built

- **Orders.** What you have, how long it lasts, and how long it must last: lead time, days until the next order arrives
  and safety. Demand is sales **plus the demand lost while the shelf was empty**, when that is known, so a SKU that sold
  little because it ran out is not under-ordered again. The rule and its test are in [orders.md](orders.md).
- **Stockout risks.** The 5% of store x SKU pairs most likely to lose sales
  tomorrow, ranked by the chance they run out (from the site's own last 28
  days) times the units they lose if they do. On open dark-store data, 73% of
  listed pairs ran out the next day, against 49% for any pair (see
  [quick-commerce.md](quick-commerce.md)). For each one: on a day a store runs
  out, units sold equal what was put on the shelf, so the median of those days
  is the refill the store actually gets. The brief compares it with the demand
  reached on 1 day in 10 and suggests the refill that closes the gap.

- **What changed.** The last 7 days against the mean of the four weeks before. A change is listed only when it is over
  three times this brand's normal week-to-week wobble. "Best week of the last five" would be true by luck for one SKU in five.

## What we took from Blinkit and Walmart

Using only public sources, we kept the ideas that fit an open, explainable tool.

- **Plan on true demand, and measure availability per dark store and SKU.** Quick commerce operators such as Blinkit
  are moving to an inventory-led model and expect better "availability, fill rates" from it
  ([YourStory, Jul 2025](https://yourstory.com/2025/07/blinkit-eyes-margin-shifts-inventory-model-sight-3000-dark-stores)).
  Reorders and refills here run on recovered demand, not on sales.
- **"The AI makes recommendations, the associate is ultimately in charge"**
  ([Walmart Global Tech](https://tech.walmart.com/content/walmart-global-tech/en_us/blog/post/walmarts-ai-powered-inventory-system-brightens-the-holidays.html)).
  Every line has a "because", and `check_answer` finds numbers no tool returned.
