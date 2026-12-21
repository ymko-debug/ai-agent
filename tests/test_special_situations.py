from datetime import date
from core.special_situations import (classify, spread_math, small_cap,
    parse_hits, build_row, weekly_due, record_special_situation)

def test_classify_narrow():
    assert classify("Agreement and Plan of Merger, $3.05 per share") == "поглинання"
    assert classify("spin-off, distribution date Jan 4") == "спін-оф"
    assert classify("plan of liquidation and dissolution") == "ліквідація"
    assert classify("quarterly results, revenue up") is None

def test_spread_math_spwh_example():
    m = spread_math(3.05, 2.805, "2027-04-14", today=date(2026, 12, 15))
    assert abs(m["spread_pct"] - 8.7) < 0.1
    assert 24 < m["annualized_pct"] < 28
    assert "Спред = (ціна угоди" in m["formula"]
    assert "річна дохідність = спред / строк" in m["formula"]

def test_spread_missing_closing_honest():
    assert spread_math(10, 9)["annualized_pct"] is None
    assert spread_math(None, 9) is None
    assert spread_math(10, 0) is None

def test_small_cap_gate():
    assert small_cap(10, 100_000_000)
    assert not small_cap(10, 300_000_000)
    assert not small_cap(10, None)
    assert not small_cap(None, 1000)

def test_parse_hits_dedupe_ticker():
    hit = {"_source": {"display_names":
        ["Sportsman's Warehouse Holdings, Inc. (SPWH) (CIK 0001540958)"],
        "ciks": ["0001540958"], "file_date": "2026-12-14", "form": "8-K"}}
    out = parse_hits({"hits": {"hits": [hit, hit]}}, "поглинання")
    assert len(out) == 1 and out[0]["ticker"] == "SPWH"

def test_build_row_and_guards():
    row, err = build_row({"company": "SPWH Co", "ticker": "SPWH",
        "event_type": "поглинання", "deal_price": 3.05, "market_price": 2.805,
        "closing_date": "2027-04-14", "risk": "антимонопольний",
        "source": "SEC 8-K 2026-12-14"}, today=date(2026, 12, 15))
    assert err == "" and row[7] == 8.7
    # Prices/spread are numbers, not text: text "3.05" was parsed by
    # Sheets as date-like "03.05" in the live SPWH row, 21 Dec 2026.
    assert row[4] == 3.05 and row[5] == 2.805
    assert isinstance(row[10], float)
    ok, msg = record_special_situation({"company": "X", "ticker": "X",
        "deal_price": 1, "market_price": 1})
    assert not ok and "джерела" in msg

def test_weekly_monday_only():
    assert weekly_due(date(2026, 12, 21))
    assert not weekly_due(date(2026, 12, 22))
    assert "_special_section" in open("core/nightly.py", encoding="utf-8").read()
    tools = open("core/chat_tools.py", encoding="utf-8").read()
    assert "screen_special_situations" in tools and "No buy verdict" in tools
