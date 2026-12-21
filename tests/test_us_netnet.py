from core.us_netnet import candidates, _quarter_periods
from datetime import date

def row(cik, val, name="Co"):
    return {"cik": cik, "val": val, "entityName": name, "end": "2026-09-30"}

T = {1: {"ticker": "AAA", "title": "A"}, 2: {"ticker": "BBB", "title": "B"},
     3: {"ticker": "CCC", "title": "C"}, 4: {"ticker": "DDD", "title": "D"}}

def test_gates_ncav_and_profit():
    ca = [row(1, 1000), row(2, 500), row(3, 1000), row(4, 1000)]
    tl = [row(1, 400), row(2, 600), row(3, 400), row(4, 400)]  # 2: NCAV<0
    sh = [row(1, 100), row(2, 100), row(3, 100)]                # 4: no shares
    ni = [row(1, 50), row(2, 50), row(3, -10), row(4, 50)]      # 3: loss
    out = candidates(ca, tl, sh, ni, T)
    assert [c["ticker"] for c in out] == ["AAA"]
    assert out[0]["ncav_per_share"] == 6.0

def test_no_ticker_skipped():
    out = candidates([row(9, 1000)], [row(9, 1)], [row(9, 10)],
                     [row(9, 5)], T)
    assert out == []

def test_quarter_periods():
    assert _quarter_periods(date(2026, 12, 21))[0] == "CY2026Q4I"
    assert _quarter_periods(date(2027, 1, 15)) == \
        ["CY2027Q1I", "CY2026Q4I", "CY2026Q3I", "CY2026Q2I"]

def test_nightly_japan_25():
    src = open("core/nightly.py", encoding="utf-8").read()
    assert "макс 25" in src and "screen_us_companies" in src
