from datetime import date
import core.financials
import core.special_situations as ss
from core.special_situations import (classify, spread_math, spread_guard,
    resolve_market_price, small_cap, parse_hits, build_row, weekly_due,
    check_special_spreads, record_special_situation)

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

def test_spread_guard_bounds_and_spwh_anomaly():
    # 29 Dec 2026: stale price gave SPWH spread 983%, published as fact.
    m = spread_math(3.05, 0.2816)
    assert m["spread_pct"] > 900
    assert "аномальний" in spread_guard(m)
    assert "поза межами -20%..50%" in spread_guard(m)
    assert spread_guard(spread_math(150, 100)) == ""   # +50% boundary
    assert spread_guard(spread_math(80, 100)) == ""    # -20% boundary
    assert spread_guard(spread_math(151, 100)) != ""
    assert spread_guard(spread_math(79.9, 100)) != ""
    assert spread_guard(None) == ""

def test_build_row_rejects_anomalous_spread():
    row, err = build_row({"company": "SPWH Co", "ticker": "SPWH",
        "event_type": "поглинання", "deal_price": 3.05,
        "market_price": 0.2816, "source": "SEC 8-K"},
        today=date(2026, 12, 29))
    assert row is None and "аномальний" in err and "не записую" in err

def test_resolve_market_price_live_overrides_stale():
    args = {"ticker": "SPWH", "market_price": 0.2816,
            "price_date": "2026-12-15"}
    out, err = resolve_market_price(
        args, today=date(2026, 12, 29),
        price_fn=lambda t: (2.58, "USD"))
    assert err == "" and out["market_price"] == 2.58
    assert out["price_date"] == "2026-12-29"
    assert args["market_price"] == 0.2816  # original untouched
    out, err = resolve_market_price(
        args, price_fn=lambda t: (None, None))
    assert out is None and "живу ціну" in err
    out, err = resolve_market_price(
        args, price_fn=lambda t: (2.4, "EUR"))
    assert out is None and "живу ціну" in err

def test_record_without_live_price_writes_nothing(monkeypatch):
    monkeypatch.setattr(ss, "resolve_market_price",
        lambda a: (None, "живу ціну SPWH у USD не отримав"))
    ok, msg = record_special_situation(
        {"company": "SPWH Co", "ticker": "SPWH", "deal_price": 3.05,
         "market_price": 0.2816, "source": "SEC 8-K"})
    assert not ok and "живу ціну" in msg

def _fake_sheet(monkeypatch, price):
    calls = []
    row = ["2026-12-21", "SPWH Co", "SPWH", "поглинання", 3.05, 0.2816,
           "2026-12-15", 983.1, "стара формула", "нема даних",
           "нема даних", "антимонопольний", "SEC 8-K", "2026-12-21"]
    monkeypatch.setattr(ss, "_sheet_api", lambda: ("id", "token", ""))
    monkeypatch.setattr(ss, "_ensure_tab", lambda i, t: None)
    def fake_http(method, url, token, payload=None):
        calls.append((method, url, payload))
        if method == "GET":
            return {"values": [ss.HEADER, row]}
        return {}
    monkeypatch.setattr(ss, "_http", fake_http)
    monkeypatch.setattr(core.financials, "_price",
                        lambda t: (price, "USD"))
    return calls

def test_weekly_check_anomaly_leaves_row_untouched(monkeypatch):
    calls = _fake_sheet(monkeypatch, 0.2816)  # glitch/stale live price
    out = check_special_spreads(today=date(2026, 12, 29))
    assert "аномальний" in out and "рядок не чіпав" in out
    assert not any(m == "POST" for m, _, _ in calls)

def test_weekly_check_sane_price_fixes_old_row(monkeypatch):
    calls = _fake_sheet(monkeypatch, 2.58)
    out = check_special_spreads(today=date(2026, 12, 29))
    assert "спред 18.2%" in out
    posts = [p for m, _, p in calls if m == "POST"]
    assert len(posts) == 1
    written = posts[0]["data"][0]["values"][0]
    assert written[5] == 2.58 and written[6] == "2026-12-29"
    assert written[7] == 18.2

def test_weekly_monday_only():
    assert weekly_due(date(2026, 12, 21))
    assert not weekly_due(date(2026, 12, 22))
    assert "_special_section" in open("core/nightly.py", encoding="utf-8").read()
    tools = open("core/chat_tools.py", encoding="utf-8").read()
    assert "screen_special_situations" in tools and "No buy verdict" in tools
