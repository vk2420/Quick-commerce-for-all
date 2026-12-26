# Your own data

```bash
qcom import blinkit_sales.csv zepto_sales.xlsx blinkit_inventory.csv
qcom brief
```

`qcom import` cleans the files, saves them as `my_sales.csv` and `my_stock.csv` in `~/.quick-commerce/`, and prints what it
did. **Compare the total units with the app's own dashboard** before you trust anything built on them. Nothing leaves your
computer. Excel files need the `excel` extra (`openpyxl`).

## Exports it recognises

| app | sales | stock | level |
|---|---|---|---|
| Blinkit | `item_id, item_name, city_name, category, date, qty_sold` | `item_id, backend_facility_name, backend_inv_qty, frontend_inv_qty, city_name` | city |
| Zepto | `Date, SKU Number, SKU Name, EAN, SKU Category, City, Sales (Qty) - Units` | not known | city |
| Instamart | `ORDERED_DATE, CITY, STORE_ID, L1_CATEGORY, PRODUCT_NAME, ITEM_CODE, UNITS_SOLD` | `City, SkuCode, SkuDescription, WarehouseQtyAvailable, OpenPoQuantity` | store (sales), city (stock) |

These column names come from public code that reads such files, not from the apps, and **no real export has been run
through them yet**. If yours differs, please open an issue with the header row only, never with data.

For any other file, use the plain names (`date`, `store` or `city`, `product`, `units`; for stock `item`, `location`,
`on_hand`, `on_order`) or write a mapping:

```bash
qcom import --template > myapp.json      # fill in your column names
qcom import export.csv --mapping myapp.json
```

The same product has a different id and name in every app. They are never merged on a guess. To join them, give
`--sku-map map.csv` with `app, app_sku, product`.

## Most app exports cannot show lost sales

They list units per city and day and say nothing about when a shelf was empty. A slow day may be low demand or no stock,
and no formula can tell from that file. The reports then say **not measured** instead of 0%, and the stockout list is
skipped. Orders and weekly changes still work, on plain sales. To measure lost sales you need `oos_hours`: selling
hours (out of 16) each SKU was out of stock per store and day.

## What happens to messy cells

| in the file | what is done |
|---|---|
| `1,234`, `1,23,456`, `₹ 45.50`, `(5)` | read as the number |
| units or dates that cannot be read | row left out and shown; over 20% of rows: file refused |
| `03-04-2026` | day first if another date in the file proves it, else you are asked (`--dates dmy`) |
| several rows for one day, place and SKU | added up |
| rows that are exact copies | counted once, with a warning (`--repeats sum` if they are real) |
| blank units | unknown, not zero |
| no row for a day | zero sales if the file never shows a zero, else not listed (`--missing-days`) |
| a whole day missing | unknown |
| negative units | returns: taken off that day, never below zero |
| `oos_hours` above 16 | read as hours out of 24 and scaled |
| a day over 8 times the usual, a half-finished last day | kept, with a warning |
| two files with the same day, place and SKU | the last file given wins |
