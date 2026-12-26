"""Messy files must either come out right or be refused with a reason. Nothing may change in silence."""

import json

import numpy as np
import pandas as pd
import pytest

from quick_commerce import brief, data, engine, importer, workspace

DAYS = pd.date_range("2026-01-01", periods=42)


def write(path, rows, header=None):
    text = "\n".join([",".join(header or rows[0].keys())] + [",".join(f'"{v}"' for v in r.values()) for r in rows])
    path.write_text(text)
    return str(path)


def plain(**changes):
    rows = [{"date": d.date(), "store": s, "product": p, "units": 10 + i % 3}
            for i, d in enumerate(DAYS) for s in ("S1", "S2") for p in ("A", "B")]
    return [{**r, **changes} for r in rows]


def blinkit(units=lambda i: 12, fmt="%Y-%m-%d", days=DAYS):
    return [{"item_id": 101, "item_name": "Masala Chips 50g", "manufacturer_id": 9, "manufacturer_name": "Demo",
             "city_id": 1, "city_name": c, "category": "Snacks", "date": d.strftime(fmt), "qty_sold": units(i), "mrp": 240}
            for i, d in enumerate(days) for c in ("Bangalore", "Mumbai")]


def zepto(days=DAYS):
    return [{"Date": d.strftime("%d-%m-%Y"), "SKU Number": "u-1", "SKU Name": "Masala Chips (50 g)", "EAN": "890001",
             "SKU Category": "Munchies", "City": "Bengaluru", "Sales (Qty) - Units": 5, "MRP": 20,
             "Gross Merchandise Value": 100} for d in days]


@pytest.mark.parametrize("text, value", [("1,234", 1234), ("1,23,456", 123456), ("₹ 45.50", 45.5), ("Rs. 1,000.5", 1000.5),
                                         ("(5)", -5), ("-1,200", -1200), ("7", 7), ("1,2", None), ("12 pcs", None), ("", None),
                                         ("1.234,56", None), ("inf", None)])
def test_numbers_as_people_write_them(text, value):
    got = importer.to_number(pd.Series([text]))[0]
    assert np.isnan(got) if value is None else got == value


def test_day_and_month_are_never_guessed():
    d, how = importer.to_dates(pd.Series(["03-04-2026", "13-04-2026"]))
    assert how == "day first" and list(d.dt.month) == [4, 4]
    with pytest.raises(ValueError, match="--dates"):
        importer.to_dates(pd.Series(["03-04-2026", "05-06-2026"]))
    assert importer.to_dates(pd.Series(["03-04-2026"]), "mdy")[0][0] == pd.Timestamp("2026-03-04")
    with pytest.raises(ValueError, match="mix"):
        importer.to_dates(pd.Series(["13-04-2026", "04-13-2026"]))
    d, _ = importer.to_dates(pd.Series(["2026-01-05T10:00:00", "20260106", "7-Jan-26", "2026-02-31", "05-Jan", "1/1/2062"]), "dmy")
    assert list(d[:3]) == list(pd.to_datetime(["2026-01-05", "2026-01-06", "2026-01-07"])) and d[3:].isna().all()


def test_indian_numbers_and_dates_survive(tmp_path):
    rows = [{**r, "date": r["date"].strftime("%d/%m/%Y"), "units": "1,234"} for r in plain()]
    got = importer.load([write(tmp_path / "a.csv", rows)])
    assert got.sales["units"].sum() == 1234 * len(rows) and not got.warnings
    assert got.sales["date"].max() == DAYS[-1]


def test_order_lines_are_added_up(tmp_path):
    lines = [{**r, "order": f"{i}-{k}", "units": 1 + k} for i, r in enumerate(plain()) for k in range(3)]
    got = importer.load([write(tmp_path / "a.csv", lines)])
    assert len(got.sales) == len(plain()) and (got.sales["units"] == 6).all()
    assert any("added up" in n for n in got.notes)


def test_a_file_pasted_twice_is_counted_once_and_single_units_are_not(tmp_path):
    once = plain()
    f = write(tmp_path / "a.csv", once + once[:40])
    got = importer.load([f])
    assert got.sales["units"].sum() == sum(r["units"] for r in once) and "exact copies" in got.warnings[0]
    assert importer.load([f], repeats="sum").sales["units"].sum() > got.sales["units"].sum()
    singles = [{**r, "units": 1} for r in once for _ in range(2)]           # two shoppers, one each
    assert (importer.load([write(tmp_path / "b.csv", singles)]).sales["units"] == 2).all()


def test_days_without_a_sale_are_zero_unless_the_file_shows_zeros(tmp_path):
    rows = plain()
    gaps = [r for i, r in enumerate(rows) if i % 5]
    got = importer.load([write(tmp_path / "a.csv", gaps)])
    assert (got.sales["units"] == 0).sum() == pytest.approx(len(rows) / 5, abs=2)
    assert "read as zero sales" in " ".join(got.warnings)
    shown = [{**r, "units": 0} if i % 7 == 1 else r for i, r in enumerate(gaps, 0)]
    got = importer.load([write(tmp_path / "b.csv", shown)])
    assert len(got.sales) == len(gaps) and "not listed" in " ".join(got.notes)


def test_a_delisted_sku_is_not_filled_with_zeros_forever(tmp_path):
    rows = [r for r in plain() if r["product"] == "A" or r["date"] < DAYS[8].date()]
    got = importer.load([write(tmp_path / "a.csv", rows)]).sales
    assert got[got["product"] == "B"]["date"].max() < DAYS[8]


def test_unknown_is_not_zero(tmp_path):
    rows = plain()
    for r in rows[:4]:
        r["units"] = ""
    rows[10]["units"] = "ten"
    got = importer.load([write(tmp_path / "a.csv", rows)])
    assert got.sales["units"].isna().sum() == 4 and (got.sales["units"] == 0).sum() == 0
    text = " ".join(got.warnings)
    assert "blank units" in text and "'ten'" in text
    p = data.from_sales(got.sales, "x", [], [])
    assert np.isnan(p.sales).sum() == 5


@pytest.mark.parametrize("change, message", [
    ({"date": "soon"}, "no usable date"), ({"store": ""}, "no store"), ({"units": "n/k"}, "not a number")])
def test_a_mostly_unreadable_file_is_refused(tmp_path, change, message):
    with pytest.raises(ValueError, match=message):
        importer.load([write(tmp_path / "a.csv", plain(**change))])


def test_files_that_cannot_work_are_refused_in_words(tmp_path):
    (tmp_path / "empty.csv").write_text("")
    with pytest.raises(ValueError, match="empty"):
        importer.load([str(tmp_path / "empty.csv")])
    with pytest.raises(ValueError, match="missing column.*units.*mapping"):
        importer.load([write(tmp_path / "a.csv", [{"date": "2026-01-01", "store": "S", "product": "A"}])])
    short = [r for r in plain() if r["date"] < DAYS[5].date()]
    with pytest.raises(ValueError, match="at least 14"):
        data.load_csv(write(tmp_path / "b.csv", short))


def test_stock_hours_out_of_range_are_not_clipped_in_silence(tmp_path):
    rows = [{**r, "oos_hours": 24 if i == 0 else 12 if i == 1 else "?" if i == 2 else 0} for i, r in enumerate(plain())]
    got = importer.load([write(tmp_path / "a.csv", rows)])
    assert sorted(got.sales["oos_hours"].dropna().unique()) == [0, 8, 16]
    assert "out of 24" in " ".join(got.warnings) and "1 rows have no usable oos_hours" in " ".join(got.warnings)


def test_returns_missing_days_typos_and_half_days_are_named(tmp_path):
    rows = [r for r in plain() if r["date"] != DAYS[20].date()]
    rows[0]["units"], rows[50]["units"] = -3, 1000
    for r in rows[-4:]:
        r["units"] = 1
    text = " ".join(importer.load([write(tmp_path / "a.csv", rows)]).warnings)
    for word in ("returns", "whole day(s) are missing", "over 8 times", "the last day"):
        assert word in text, word
    p = data.load_csv(str(tmp_path / "a.csv"))
    assert len(p.dates) == 42 and np.isnan(p.sales[:, 20]).all()            # the calendar keeps its gap


def test_app_exports_are_recognised_and_combined(tmp_path):
    f = tmp_path / "blinkit.csv"
    write(f, blinkit())
    f.write_text("Sales report\nGenerated for Demo\n" + f.read_text())
    g = write(tmp_path / "zepto.csv", zepto())
    m = tmp_path / "map.csv"
    m.write_text("app,app_sku,product\nBlinkit,101,Chips 50\nZepto,890001,Chips 50\n")
    got = importer.load([str(f), g], sku_map=str(m))
    s = got.sales
    assert set(s["city"]) == {"Blinkit Bengaluru", "Blinkit Mumbai", "Zepto Bengaluru"}
    assert set(s["product"]) == {"Chips 50"} and s["units"].sum() == 42 * (24 + 5)
    assert "skipped 2 line(s)" in " ".join(got.notes) and "day first" in " ".join(got.notes)
    names = set(importer.load([str(f), g]).sales["product"])
    assert names == {"Masala Chips 50g", "Masala Chips (50 g)"}             # never merged on a guess


def test_a_renamed_sku_keeps_one_history_and_two_skus_with_one_name_stay_apart(tmp_path):
    rows = blinkit()
    for r in rows[40:]:
        r["item_name"], r["category"] = "Masala Chips NEW", "Chips"
    s = importer.load([write(tmp_path / "a.csv", rows)]).sales
    assert set(s["product"]) == {"Masala Chips NEW"} and len(data.from_sales(s, "x", [], []).keys) == 2
    twin = [{**r, "item_id": 102} for r in blinkit()]
    s = importer.load([write(tmp_path / "b.csv", blinkit() + twin)]).sales
    assert set(s["product"]) == {"Masala Chips 50g [101]", "Masala Chips 50g [102]"}


def test_overlapping_files_do_not_double_sales(tmp_path):
    a = write(tmp_path / "a.csv", blinkit(days=DAYS[:30]))
    b = write(tmp_path / "b.csv", blinkit(units=lambda i: 13, days=DAYS[20:]))
    got = importer.load([a, b])
    assert got.sales["units"].sum() == 2 * (20 * 12 + 22 * 13) and "more than one file" in " ".join(got.warnings)


def test_mapping_file_and_excel(tmp_path):
    rows = [{"Order Day": r["date"].strftime("%d.%m.%Y"), "Town": "Pune", "Code": "A1", "Sold": r["units"]} for r in plain()[::4]]
    x = tmp_path / "a.xlsx"
    pd.DataFrame(rows).to_excel(x, index=False, startrow=3)
    m = {"app": "MyApp", "dates": "dmy", "columns": {"date": "Order Day", "city": "Town", "id": "Code", "units": "Sold"}}
    s = importer.load([str(x)], mapping=m).sales
    assert set(s["city"]) == {"MyApp Pune"} and len(s) == 42
    with pytest.raises(ValueError, match="not in the file"):
        importer.load([str(x)], mapping={**m, "columns": {**m["columns"], "units": "Units"}})
    assert set(json.loads(json.dumps(importer.TEMPLATE))["columns"]) >= {"date", "city", "units"}


def test_without_stock_hours_lost_sales_are_not_measured_rather_than_zero(tmp_path, monkeypatch):
    from quick_commerce.pack import qcom_analyse, qcom_where_lost
    monkeypatch.setenv("QCOM_HOME", str(tmp_path / "home"))
    f = write(tmp_path / "a.csv", plain())
    out = qcom_analyse(f)
    assert out["summary"]["lost_units"] is None and "not_measured" in out["summary"]
    report = (tmp_path / "home" / "qcom_report.md").read_text()
    assert "Not measured" in report and "0.0% of estimated demand" not in report and "nan" not in report.lower()
    assert "not_measured" in qcom_where_lost("city")
    r = engine.analyse(data.load_csv(f))
    assert r["risk_list"] is None and r["scorecard"]["because"].str.contains("not measured").all()
    b = brief.build(f)
    assert "risks" not in b and "not measured" in b["report_markdown"]


def test_import_then_brief_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setenv("QCOM_HOME", str(tmp_path / "home"))
    sales = write(tmp_path / "s.csv", blinkit())
    stock = [{"created_at": d, "backend_facility_name": f, "item_id": 101, "item_name": "Masala Chips 50g",
              "backend_inv_qty": q, "frontend_inv_qty": 6, "city_name": c}
             for d, q in (("2026-02-10", 500), ("2026-02-11", 10)) for f, c in (("F1", "Bangalore"), ("F2", "Bangalore"), ("M1", "Mumbai"))]
    got = brief.import_files([sales, write(tmp_path / "i.csv", stock)])
    assert got["sales"]["units"] == 42 * 24 and got["stock"]["rows_matching_sales"] == 2
    st = pd.read_csv(workspace.path("my_stock.csv")).set_index("location")["on_hand"]
    assert dict(st) == {"Blinkit Bengaluru": 32, "Blinkit Mumbai": 16}       # newest day, both facilities, both shelves
    b = brief.build(lead_time=3, safety_days=1)
    rows = {r["location"]: r["order_qty"] for r in b["reorders"]["rows"]}
    assert rows == {"Blinkit Bengaluru": 12 * 11 - 32, "Blinkit Mumbai": 12 * 11 - 16}
    assert "no open-order quantity" in b["report_markdown"]
    assert brief.demo()["reorders"]["lines"] > 0 and brief.load_config()["sales"].endswith("my_sales.csv")
    assert "reorders" in brief.build(sales)["skipped"]                      # saved stock is not used for another file
