import numpy as np
import pandas as pd
import pytest

from quick_commerce import intraday as I
from quick_commerce.cli import main
from quick_commerce.pack import pack, qcom_refill


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("QCOM_HOME", str(tmp_path / "home"))


@pytest.fixture(scope="module")
def world():
    return I.synthetic_hours(stores=8, products=30, days=40, seed=5)


def export(h, path, last_hour=11, stock="on_hand", drop_quiet=False):
    """What an owner's till would export: long rows, today cut off at last_hour."""
    n, T, _ = h.units.shape
    i, j, hr = [a.ravel() for a in np.meshgrid(np.arange(n), np.arange(T), np.arange(24), indexing="ij")]
    df = pd.DataFrame({"date": h.dates[j].strftime("%Y-%m-%d"), "hour": hr, "store": h.keys["store"].to_numpy()[i],
                       "sku": h.keys["product"].to_numpy()[i], "category": h.keys["category"].to_numpy()[i],
                       "city": "Northgate", "qty": h.units.ravel(),
                       stock: h.on_hand.ravel() if stock == "on_hand" else h.oos.ravel().astype(int)})
    df = df[(j < T - 1) | (hr <= last_hour)]
    if drop_quiet:                                    # hours without a sale leave no row, except when the shelf is first empty
        df = df[(df["qty"] > 0) | (df["hour"] == 0)]
    df.to_csv(path, index=False)
    return str(path)


def test_replay_beats_every_simple_rule_where_stock_is_known(world):
    b = I.backtest(world[0], days=5)
    assert I.verdict(b)["beats_every_simple_rule"]
    assert b["lists"]["midday_check"]["ran_out_by_close"] > 2 * b["ran_out_any_pair_on_shelf"]
    assert abs(b["mean_chance_given"] - b["ran_out_any_pair_on_shelf"]) < 0.08      # chances mean what they say
    assert abs(b["shelf_level_covered_the_day"] - 0.8) < 0.08


def test_check_never_reads_hours_after_the_check(world):
    h, _ = world
    a = I.check(h)
    late = I.Hours(h.keys, h.dates, h.units.copy(), h.oos.copy(), h.discount, h.holiday, h.on_hand.copy(), h.source)
    late.units[:, -1, 12:] = 99
    late.oos[:, -1, 12:] = True
    late.on_hand[:, -1, 12:] = 0
    b = I.check(late)
    assert a["at_risk"] == b["at_risk"] and a["empty_now"] == b["empty_now"]


def test_replay_list_does_not_move_when_later_days_change(world):
    h, _ = world
    t = 34
    cut = I.Hours(h.keys, h.dates[:t + 1], h.units[:, :t + 1], h.oos[:, :t + 1], h.discount[:, :t + 1], h.holiday[:t + 1],
                  h.on_hand[:, :t + 1])
    s = I.Settings()

    def rank(x):
        p, prof = I.daily_panel(x, t)
        return I.score(I._day(x, p, prof, t, s), I.fit_risk(I._past(x, p, prof, t, s, {}), s))["rank"]

    assert np.allclose(rank(h), rank(cut))


def test_csv_gives_the_same_answer_as_the_arrays(world, tmp_path):
    h, _ = world
    a, b = I.check(h), I.build(export(h, tmp_path / "h.csv"))
    assert [r["product"] for r in a["at_risk"]] == [r["product"] for r in b["at_risk"]]
    assert a["at_risk"][0]["send"] == b["at_risk"][0]["send"]


def test_missing_hours_keep_the_last_stock_and_are_reported(world, tmp_path):
    h, _ = world
    got = I.load_hourly_csv(export(h, tmp_path / "h.csv", drop_quiet=True))
    assert np.allclose(np.nan_to_num(got.units[:, :-1]), h.units[:, :-1])
    assert np.array_equal(got.on_hand[:, :-1], h.on_hand[:, :-1])


def test_dates_are_never_guessed_and_repairs_are_reported(world, tmp_path):
    f = export(world[0], tmp_path / "h.csv")
    df = pd.read_csv(f, dtype=str)
    df = df[df["date"] <= "2026-02-12"]
    df["date"] = pd.to_datetime(df["date"]).dt.strftime("%d/%m/%Y")
    df.loc[df.index[0], "qty"] = "oops"
    df.loc[df.index[1], "qty"] = "1,234"
    df.to_csv(f, index=False)
    got = I.load_hourly_csv(f)                                       # a 13th or later settles it
    assert got.dates[0] == pd.Timestamp("2026-01-05") and np.nanmax(got.units) == 1234
    assert any("1 rows have blank or unreadable units" in w for w in got.notes)
    df[df["date"].str[:2].astype(int) <= 12].to_csv(f, index=False)
    with pytest.raises(ValueError, match="--dates dmy"):
        I.load_hourly_csv(f)
    assert I.load_hourly_csv(f, "dmy").dates[0] == pd.Timestamp("2026-01-05")


def test_without_stock_counts_it_gives_a_level_not_a_quantity(world, tmp_path):
    out = I.build(export(world[0], tmp_path / "h.csv", stock="out_of_stock"))
    assert all(r["do"].startswith("refill to") and "send" not in r for r in out["at_risk"])
    assert any("no on_hand column" in w for w in out["warnings"])


def test_send_is_never_negative_and_fills_to_the_level(world):
    c = I.check(world[0])
    assert c["at_risk"]
    for r in c["at_risk"] + c["empty_now"]:
        assert r["send"] == max(r["refill_to"] - r["on_hand"], 0)


def test_more_cover_sends_more_and_loses_less(world):
    a = I.amount_test(*world, days=4)
    lo, hi = a["this check, 60% cover"], a["this check, 90% cover"]
    assert hi["units_sent"] > lo["units_sent"] and hi["units_lost_after_refill"] < lo["units_lost_after_refill"]
    assert lo["units_lost_after_refill"] < a["no refill"]["units_lost_after_refill"]


def test_delisted_pairs_are_left_out(world, tmp_path):
    h, _ = world
    f = export(h, tmp_path / "h.csv")
    df = pd.read_csv(f)
    gone = (df["store"] == "DS-000") & (df["sku"] == "SNK-000") & (df["date"] > str(h.dates[20].date()))
    df[~gone].to_csv(f, index=False)
    got = I.load_hourly_csv(f)
    i = got.keys.index[(got.keys["store"] == "DS-000") & (got.keys["product"] == "SNK-000")][0]
    assert got.listed[i, 20] and not got.listed[i, 21:].any()
    c = I.check(got)
    assert ("DS-000", "SNK-000") not in {(r["store"], r["product"]) for r in c["at_risk"] + c["empty_now"]}


@pytest.mark.parametrize("change, message", [
    (lambda d: d.drop(columns="on_hand"), "needs on_hand"),
    (lambda d: d.drop(columns="hour"), "missing column"),
    (lambda d: d.assign(hour=25), "whole hour"),
    (lambda d: d[~((d["date"] == d["date"].max()) & (d["hour"] > 8))], "--at 9"),
    (lambda d: d[d["date"] >= "2026-02-01"], "21 full days"),
])
def test_bad_files_say_what_to_fix(world, tmp_path, change, message):
    f = export(world[0], tmp_path / "h.csv")
    change(pd.read_csv(f)).to_csv(f, index=False)
    with pytest.raises(ValueError, match=message):
        I.build(f)


@pytest.mark.parametrize("kw", [{"at": 6}, {"at": 22}, {"at": 21, "arrives_in": 2}, {"service": 1.0}, {"list_share": 0}])
def test_impossible_settings_are_refused(kw):
    with pytest.raises(ValueError):
        I.Settings(**kw)


def test_a_check_that_loses_says_so():
    row = lambda a, b: {"ran_out_by_close": a, "lost_units_on_list": b}
    lists = {k: row(0.4, 0.1) for k in I.LABELS} | {"midday_check": row(0.6, 0.2), "fastest_this_morning": row(0.5, 0.3)}
    v = I.verdict({"lists": lists})
    assert not v["beats_every_simple_rule"] and v["not_beaten_on_both"] == ["fastest sellers this morning (as good or better on lost units caught)"]


def test_cli_and_tool(world, tmp_path, capsys):
    f = export(world[0], tmp_path / "h.csv")
    main(["refill", f, "--test"])
    text = capsys.readouterr().out
    assert "Empty now" in text and "Would the 12:00 check have worked?" in text
    assert qcom_refill in pack().tools
    out = qcom_refill(hourly_file=f)
    assert out["receipts"]["source"] == "h.csv" and "chance_out_by_close" in out["receipts"]["formulas"]
    every = qcom_refill(hourly_file=f, list_share=1.0)
    assert len(every["at_risk"]) == 50 < every["at_risk_count"] == len(pd.read_csv(every["files"][0])) - every["empty_now_count"]
    with pytest.raises(SystemExit):
        main(["refill"])
