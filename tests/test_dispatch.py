import json

import numpy as np
import pandas as pd
import pytest

from quick_commerce import data, dispatch as D
from quick_commerce.cli import main
from quick_commerce.pack import pack, qcom_stores


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("QCOM_HOME", str(tmp_path / "home"))


def files(tmp_path, sold=None, stock=None, warehouse="item,on_hand\nCola,30\n", city="North", days=30):
    """Stores A and B sell 10 and 20 Cola a day, unless told otherwise."""
    sold = sold or {("A", "Cola"): 10, ("B", "Cola"): 20}
    rows = [(d.date(), city, s, p, u, 0) for d in pd.date_range("2026-01-01", periods=days) for (s, p), u in sold.items()]
    pd.DataFrame(rows, columns=["date", "city", "store", "product", "units", "oos_hours"]).to_csv(tmp_path / "sales.csv", index=False)
    (tmp_path / "stock.csv").write_text(stock or "item,location,on_hand,on_order\nCola,A,0,0\nCola,B,0,0\n")
    (tmp_path / "wh.csv").write_text(warehouse)
    return [str(tmp_path / f) for f in ("sales.csv", "stock.csv", "wh.csv")]


def lines(out):
    d = pd.read_csv([f for f in out["files"] if f.endswith("store_refill_all.csv")][0], dtype={"store": str, "item": str})
    return d.set_index(["store", "item"])


def test_scarce_stock_leaves_stores_with_equal_days(tmp_path):
    out = D.build(*files(tmp_path), D.Settings(cover_days=2))
    d = lines(out)
    assert d.loc[("A", "Cola"), "send"] == 10 and d.loc[("B", "Cola"), "send"] == 20      # one day each
    assert out["units_short"] == 30 and out["skus_short"] == 1
    assert set(d["held_back_by"]) == {"warehouse"}


def test_the_emptier_store_comes_first_and_the_truck_already_out_counts(tmp_path):
    f = files(tmp_path, stock="item,location,on_hand,on_order\nCola,A,0,0\nCola,B,10,30\n", warehouse="item,on_hand\nCola,8\n")
    d = lines(D.build(*f, D.Settings(cover_days=2)))
    assert d.loc[("A", "Cola"), "send"] == 8 and d.loc[("B", "Cola"), "send"] == 0


def test_enough_stock_fills_every_store_and_no_more(tmp_path):
    out = D.build(*files(tmp_path, warehouse="item,on_hand\nCola,500\n"), D.Settings(cover_days=2))
    assert lines(out)["send"].tolist() == [20, 40] and out["units_short"] == 0


def test_cases_shelf_life_and_truck_limit(tmp_path):
    f = files(tmp_path, warehouse="item,on_hand\nCola,500\n")
    p, lim = tmp_path / "p.csv", tmp_path / "l.csv"
    p.write_text("product,case_pack,shelf_life_days\nCola,12,\n")
    assert lines(D.build(*f, D.Settings(cover_days=2), str(p)))["send"].tolist() == [24, 48]
    p.write_text("product,case_pack,shelf_life_days\nCola,12,2\n")                    # 1.4 days sellable -> 1 whole day: 10 and 20
    out = D.build(*f, D.Settings(cover_days=2), str(p))
    assert lines(out)["send"].tolist() == [0, 12]
    assert any("outlast the shelf life" in w for w in out["warnings"])
    lim.write_text("store,max_units\nA,5\n")
    out = D.build(*f, D.Settings(cover_days=2), None, str(lim))
    d = lines(out)
    assert d["send"].tolist() == [5, 40] and d.loc[("A", "Cola"), "held_back_by"] == "truck limit"
    assert any("no limit" in w for w in out["warnings"])


def test_a_city_warehouse_only_feeds_its_own_city(tmp_path):
    f = files(tmp_path, warehouse="item,city,on_hand\nCola,South,500\nCola,North,3\n")
    assert lines(D.build(*f, D.Settings(cover_days=2)))["send"].sum() == 3


def test_unknown_stock_is_not_zero(tmp_path):
    f = files(tmp_path, stock="item,location,on_hand,on_order\nCola,A,,0\n", warehouse="item,on_hand\nCola,500\n")
    with pytest.raises(ValueError, match="no store-SKU"):
        D.build(*f, D.Settings(cover_days=2))
    f = files(tmp_path, stock="item,location,on_hand,on_order\nCola,A,0,0\n", warehouse="item,on_hand\nCola,500\n")
    out = D.build(*f, D.Settings(cover_days=2))
    assert len(lines(out)) == 1 and any("stock unknown" in w for w in out["warnings"])
    assert len(lines(D.build(*f, D.Settings(cover_days=2), missing_stock_is_zero=True))) == 2


def test_bad_files_are_refused_with_a_reason(tmp_path):
    for wh, why in (("item,qty\nCola,3\n", "missing columns"), ("item,on_hand\nCola,3\nCola,4\n", "more than once"),
                    ("item,on_hand\nPepsi,3\n", "matches the sales file"), ("item,on_hand\nCola,-3\n", "matches the sales file")):
        with pytest.raises(ValueError, match=why):
            D.build(*files(tmp_path, warehouse=wh))
    with pytest.raises(ValueError):
        D.Settings(every=0)


def test_share_out_never_oversends():
    rng = np.random.default_rng(3)
    for trial in range(30):
        n, m, k = 200, 12, 9
        src, store = rng.integers(0, m, n), rng.integers(0, k, n)
        pack_of = rng.choice([1, 4, 12], m)[src].astype(float)
        want = rng.integers(0, 60, n) * pack_of
        avail, limit = rng.integers(0, 900, m).astype(float), rng.integers(0, 900, k).astype(float)
        level, have = rng.uniform(0.1, 20, n), rng.uniform(0, 30, n)
        free = D.share_out(level, have, want, pack_of, src, avail)
        same = D.share_out(level, have, want, pack_of, src, avail, store, np.full(k, np.inf))
        assert np.allclose(free, same)                                               # the fast path and the loop agree
        for q in (free, D.share_out(level, have, want, pack_of, src, avail, store, limit)):
            assert (q <= want).all() and np.allclose(q % pack_of, 0)
            assert (np.bincount(src, weights=q, minlength=m) <= avail + 1e-9).all()
        assert (np.bincount(store, weights=q, minlength=k) <= limit + 1e-9).all()


def test_replay_ranks_and_never_sees_the_future():
    p, truth = data.synthetic(seed=21)
    r = D.replay(p, truth)
    short = r["results"][0.7]
    assert all(short["plan"]["served"] > v["served"] for k, v in short.items() if k != "plan")
    assert not D.verdict(r)["beaten_by"]
    a = D._known(p, 60)
    p.sales[:, 60:] = 999
    assert np.allclose(a, D._known(p, 60), equal_nan=True)


def test_verdict_reports_a_loss():
    row = {k: {"served": 0.9, "left_days": 1.0} for k in D.RULES}
    row["cut"] = {"served": 0.91, "left_days": 1.0}
    row["biggest"] = {"served": 0.95, "left_days": 1.4}
    v = D.verdict({"results": {0.7: row}})
    assert len(v["beaten_by"]) == 1 and "same percentage" in v["beaten_by"][0] and len(v["ties_with"]) == 2


def test_learnt_cover_serves_the_target():
    y = np.random.default_rng(1).poisson(20, (50, 40)).astype(float)
    lo, hi = (D.learn_cover(y, D.Settings(fill_rate=f)) for f in (0.9, 0.99))
    assert 1 <= lo < hi < 2
    assert D.learn_cover(y, D.Settings(every=2, fill_rate=0.95)) >= 2


def test_command_and_tool(tmp_path, capsys):
    f = files(tmp_path, days=45)
    main(["stores", f[0], "--stock", f[1], "--warehouse", f[2], "--test"])
    page = capsys.readouterr().out
    assert "Warehouse to store refill plan" in page and "Would the plan have worked?" in page
    main(["stores", "--demo", "--json"])
    assert json.loads(capsys.readouterr().out)["units"] > 0
    assert qcom_stores in pack().tools
    out = qcom_stores(sales_file=f[0], stock_file=f[1], warehouse_file=f[2])
    assert out["receipts"]["formulas"] and out["first_lines"][0]["because"]
    json.dumps(out, default=float)
    with pytest.raises(ValueError):
        qcom_stores()
