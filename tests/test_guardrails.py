"""Try to break the guardrails: bad stock files, invented numbers."""

import asyncio

import numpy as np
import pandas as pd
import pytest

from quick_commerce import brief, inventory_sim, workspace
from quick_commerce.answer_check import Ledger


# ---------------------------------------------------------------- stock file
@pytest.fixture
def params():
    n = 6
    return pd.DataFrame({"item": [f"SKU-{i}" for i in range(n)], "location": "North", "abc": "A",
                         "daily_demand": 10.0, "min_reorder_point": 50.0, "max_order_up_to": 100.0})


def _stock(**changes):
    st = pd.DataFrame({"item": [f"SKU-{i}" for i in range(6)], "location": "North",
                       "on_hand": [20.0] * 6, "on_order": [0.0] * 6})
    for c, v in changes.items():
        st[c] = v
    return st


def _propose(params, stock, **kw):
    o = inventory_sim.propose_orders(params, stock, **kw)
    return list(o["item"]), " | ".join(o.attrs["warnings"])


def test_clean_stock_orders_everything_without_warnings(params):
    assert _propose(params, _stock()) == ([f"SKU-{i}" for i in range(6)], "")


def test_real_zero_stock_is_still_ordered(params):
    items, warnings = _propose(params, _stock(on_hand=0))
    assert len(items) == 6 and not warnings


def test_missing_stock_is_unknown_not_zero(params):
    items, warnings = _propose(params, _stock().head(2))
    assert items == ["SKU-0", "SKU-1"]
    assert "4 of 6" in warnings and "SKU-2 at North" in warnings
    items, warnings = _propose(params, _stock().head(2), missing_is_zero=True)
    assert len(items) == 6 and "read as zero stock" in warnings


@pytest.mark.parametrize("value, reason", [(-500.0, "negative"), (np.nan, "blank"), ("n/a", "blank"), (np.inf, "blank")])
def test_bad_quantity_gets_no_order_even_when_missing_is_zero(params, value, reason):
    st = _stock().astype({"on_hand": object})
    st.loc[0, "on_hand"] = value
    items, warnings = _propose(params, st, missing_is_zero=True)
    assert "SKU-0" not in items and len(items) == 5
    assert reason in warnings and "SKU-0" in warnings


def test_duplicate_and_unmatched_rows_are_reported(params):
    st = pd.concat([_stock(), _stock().head(1), _stock().head(1).assign(item="TYPO")])
    items, warnings = _propose(params, st)
    assert "SKU-0" not in items and len(items) == len(set(items)) == 5
    assert "more than one stock row" in warnings and "1 stock rows match nothing" in warnings


def test_stock_file_without_needed_columns_is_refused(params):
    with pytest.raises(ValueError, match="on_hand"):
        inventory_sim.propose_orders(params, _stock().drop(columns="on_hand"))
    assert "no on_order column" in _propose(params, _stock().drop(columns="on_order"))[1]


# ------------------------------------------------------- warnings in the brief
@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    mp = pytest.MonkeyPatch()
    mp.setenv("QCOM_HOME", str(tmp_path_factory.mktemp("brief")))
    yield brief.demo()
    mp.undo()


def test_clean_demo_has_no_warnings(demo):
    assert demo["warnings"] == [] and "Check before you act" not in demo["report_markdown"]


def test_partial_stock_file_does_not_inflate_the_brief(demo):
    few = workspace.path("few.csv")
    pd.read_csv(workspace.path("demo_stock.csv")).head(5).to_csv(few, index=False)
    out = brief.build(stock=str(few))
    assert out["reorders"]["lines"] <= 5
    top = out["report_markdown"].split("## 1.")[0]
    assert "Check before you act" in top and "not in the stock file" in top


def test_demo_brief_has_reasons_and_skips_reorders_without_stock(demo):
    assert demo["sections"] == ["risks", "reorders"]
    for sec in demo["sections"]:
        assert demo[sec]["rows"] and all(r["because"] for r in demo[sec]["rows"]), sec
    cfg = workspace.path(brief.CONFIG_FILE)
    saved = cfg.read_text()
    cfg.unlink()
    try:
        out = brief.build(str(workspace.path("demo_sales.csv")))
        assert out["sections"] == ["risks"] and "reorders" in out["skipped"]
        with pytest.raises(ValueError, match="no sales file"):
            brief.build()
    finally:
        cfg.write_text(saved)


# --------------------------------------------------------- invented numbers
@pytest.fixture
def ledger(demo):
    led = Ledger()
    led.record("qcom_brief", {"demo": True}, demo)
    return led


def test_true_answers_pass(ledger, demo):
    r, k = demo["reorders"], demo["risks"]
    order, risk = r["rows"][0], k["rows"][0]
    good = [demo["report_markdown"], order["because"], risk["because"],
            f"There are {r['lines']} order lines, {r['units']:,.0f} units in all.",
            f"Order {order['order_qty']:,.0f} of {order['item']} for {order['location']}.",
            f"1. {risk['product']} at {risk['store']} has a {risk['p_out_tomorrow']:.0%} chance of running out.",
            f"About {k['lost_share_last7']:.0%} of demand was lost.", "Nothing needs a decision today."]
    for text in good:
        res = ledger.check(text)
        assert res["ok"], (text[:80], res["unsupported"][:3], res["misplaced"][:3])


def test_invented_values_are_caught(ledger, demo):
    bad = [f"Order {demo['reorders']['units'] * 7 + 0.37} units.", "Order 98,765 units today.", "SNK-999 is out of stock.",
           "The list is for 2031-01-01.", "Lost demand was 63.21%.", "Ads cost 4321.5 a day."]
    for text in bad:
        res = ledger.check(text)
        assert not res["ok"] and res["unsupported"], text


def test_another_items_number_is_misplaced():
    led = Ledger()
    led.record("qcom_brief", {}, {"rows": [{"item": "SNK-001", "order_qty": 120}, {"item": "SNK-002", "order_qty": 45}]})
    assert led.check("Order 120 of SNK-001, order 45 of SNK-002.")["ok"]
    res = led.check("Order 45 of SNK-001, order 120 of SNK-002.")
    assert not res["ok"] and len(res["misplaced"]) == 2


def test_inputs_are_labelled_and_an_empty_ledger_supports_nothing():
    led = Ledger()
    assert not led.check("You need 40 units.")["ok"]
    led.record("some_tool", {"daily_demand": 41.0}, {"eoq": 383.2})
    res = led.check("At 41 a day, order 383.")
    assert res["ok"] and [x["value"] for x in res["from_inputs"]] == ["41"]


def test_small_numbers_are_not_rounded_into_existence():
    led = Ledger()
    led.record("t", {}, {"share": 0.8, "hours": 260.41})
    assert led.check("260 hours, 260.4 hours, 80%")["ok"]
    assert not led.check("1 person")["ok"] and not led.check("260.5 hours")["ok"]


def test_server_records_tools_and_checks_answers(tmp_path, monkeypatch):
    from quick_commerce.mcp_server import build_server
    monkeypatch.setenv("QCOM_HOME", str(tmp_path))
    server = build_server()

    async def go():
        tools = {t.name: t for t in await server.list_tools()}
        assert "stock_file" in str(tools["qcom_brief"])                   # wrapping keeps the signature
        await server.call_tool("qcom_brief", {"demo": True})
        return tools, str(await server.call_tool("check_answer", {"answer": "Reorder 777777 units."}))

    tools, res = asyncio.run(go())
    assert set(tools) == {"qcom_brief", "qcom_refill", "qcom_demo", "qcom_analyse", "qcom_sku", "qcom_where_lost", "check_answer"}
    assert "777777" in res and "Do not send" in res
    assert "check_answer" in server.instructions
