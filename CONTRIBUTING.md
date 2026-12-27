# Contributing

Thanks for helping. Store owners and founders will order stock on these numbers, so every
number must be traceable, testable and free of anyone's private data.

## The rules

1. **No company data, ever.** Examples, tests and docs use the fictional brand
   (`qcom demo`) or a public dataset downloaded at run time. No data files
   outside `examples/`, no file over 2 MB, no `.env`, and no company, client,
   store or person names from your own work.
2. **Code makes the numbers, models explain them.** Forecasts, lost sales,
   orders and SKU calls come from deterministic code. A new MCP tool returns
   computed values and says where they came from.
3. **Prove it offline.** Add `pytest` tests that need no network or API keys.
   If you change the maths, put the demo results before and after in the pull
   request, and compare with the simple rule a manager would use.
4. **Keep it one install.** Prefer the standard library, numpy, pandas and mcp
   before adding a package.

## Set up

```bash
git clone https://github.com/vk2420/Quick-commerce-for-all && cd Quick-commerce-for-all
uv venv && uv pip install -e ".[dev]"
uv run pytest
python3 scripts/repo_hygiene.py
```

CI runs the tests and [`scripts/repo_hygiene.py`](scripts/repo_hygiene.py) on
every pull request. The list of blocked names is private: maintainers keep it in
the `BLOCKED_TERMS` repository secret, and you can keep your own in a git-ignored
`.blocked-terms` file, one term per line.

## Where things are

| file in `src/quick_commerce/` | what it does |
|---|---|
| `data.py` | loads a CSV, FreshRetailNet or the fictional brand into one panel |
| `engine.py` | demand recovery, availability, forecast, risk list, SKU scorecard |
| `brief.py` | the daily brief |
| `intraday.py` | the midday refill check, its replay and the hourly fictional stores |
| `dispatch.py` | the warehouse-to-store refill plan and its replay |
| `pack.py`, `mcp_server.py`, `cli.py` | MCP tools, server and command line |
| `importer.py` | app exports and messy files to clean sales and stock, with a report |
| `orders.py` | order quantities, and the replay that learns the safety days |
| `answer_check.py`, `scripts/repo_hygiene.py` | shared with Supply-chain-system: a fix here probably belongs there too |
