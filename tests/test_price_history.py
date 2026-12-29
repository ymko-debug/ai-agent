"""Price-history tool tests — fake Yahoo payloads, no live calls."""
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from core import price_history as ph

NOW = datetime(2026, 12, 19, 8, 0, tzinfo=timezone.utc)


def _ts(y, m, d):
    return int(datetime(y, m, d, tzinfo=timezone.utc).timestamp())


def _payload(points, currency="USD", dividends=None, splits=None, gmtoffset=0):
    result = {
        "meta": {"currency": currency, "gmtoffset": gmtoffset},
        "timestamp": [p[0] for p in points],
        "indicators": {"quote": [{"close": [p[1] for p in points]}]},
    }
    events = {}
    if dividends is not None:
        events["dividends"] = {str(d): {"amount": a, "date": d}
                               for d, a in dividends}
    if splits is not None:
        events["splits"] = {str(d): {"date": d, "numerator": n,
                                     "denominator": dn,
                                     "splitRatio": f"{n}:{dn}"}
                            for d, n, dn in splits}
    if events:
        result["events"] = events
    return {"chart": {"result": [result], "error": None}}


def test_lulu_no_dividends_empty_list():
    pts = [(_ts(2025, 1, 2), 400.0), (_ts(2026, 6, 1), 80.0),
           (_ts(2026, 12, 18), 92.37)]
    out = ph.parse_chart_payload("LULU", _payload(pts), now=NOW)
    assert out["last_price"] == 92.37 and out["last_date"] == "2026-12-18"
    assert out["range_2y"]["max"] == 400.0
    assert out["range_2y"]["max_date"] == "2025-01-02"
    assert out["range_1y"]["min"] == 80.0  # 2025 point outside 1y
    assert out["range_1y"]["max"] == 92.37
    assert out["dividends"] == [] and out["splits"] == []
    assert out["trading_days"] == 3
    assert any("200 днів" in w for w in out["warnings"])
    assert out["ma50"] is None and out["above_ma200"] is None


def test_cookpad_dividends_and_split():
    pts = [(_ts(2025, 3, 3), 130.0), (_ts(2026, 12, 18), 109.0)]
    payload = _payload(
        pts, currency="JPY",
        dividends=[(_ts(2026, 9, 29), 5.0), (_ts(2026, 3, 30), 5.0)],
        splits=[(_ts(2026, 1, 5), 2, 1)])
    out = ph.parse_chart_payload("2193.T", payload, now=NOW)
    assert [d["amount"] for d in out["dividends"]] == [5.0, 5.0]
    assert out["dividends"][0]["date"] == "2026-03-30"  # sorted
    assert out["splits"] == [{"date": "2026-01-05", "ratio": "2:1"}]
    assert out["currency"] == "JPY"


def test_saita_regional_ticker_1999_f():
    pts = [(_ts(2026, 12, 15), 3640.0), (_ts(2026, 12, 18), 3630.0)]
    out = ph.parse_chart_payload(
        "1999.F", _payload(pts, currency="JPY", gmtoffset=32400), now=NOW)
    assert out["symbol"] == "1999.F"
    assert out["last_price"] == 3630.0
    assert out["dividends"] == []


def test_null_close_skipped_not_last():
    pts = [(_ts(2026, 12, 17), 50.0), (_ts(2026, 12, 18), None)]
    out = ph.parse_chart_payload("LULU", _payload(pts), now=NOW)
    assert out["last_price"] == 50.0 and out["last_date"] == "2026-12-17"
    assert out["trading_days"] == 1


def test_length_mismatch_is_explicit_error():
    payload = _payload([(_ts(2026, 12, 18), 10.0)])
    payload["chart"]["result"][0]["timestamp"].append(_ts(2026, 12, 17))
    with pytest.raises(ValueError, match="різної довжини"):
        ph.parse_chart_payload("LULU", payload, now=NOW)


def test_no_data_is_error_not_zeros():
    with pytest.raises(ValueError, match="даних нема"):
        ph.parse_chart_payload("NOPE", {"chart": {"result": None,
                                                  "error": {"code": "Not Found"}}},
                               now=NOW)
    with pytest.raises(ValueError, match="даних нема"):
        ph.parse_chart_payload("NOPE", _payload([]), now=NOW)


def test_stale_last_close_warns():
    pts = [(_ts(2026, 11, 2), 44.0)]
    out = ph.parse_chart_payload("LULU", _payload(pts), now=NOW)
    assert out["warnings"] and "старі дані" in out["warnings"][0]


def test_fetch_sends_range_events_and_user_agent():
    payload = _payload([(_ts(2026, 12, 18), 92.37)])
    resp = MagicMock()
    resp.json.return_value = payload
    resp.raise_for_status.return_value = None
    client = MagicMock()
    client.get.return_value = resp
    client.__enter__.return_value = client
    with patch.object(ph.httpx, "Client", MagicMock(return_value=client)):
        out = ph.fetch_price_history("lulu")
    assert out["symbol"] == "LULU" and out["last_price"] == 92.37
    _, kwargs = client.get.call_args
    assert kwargs["params"] == {"range": "2y", "interval": "1d",
                                "events": "div,split"}
    assert "Mozilla" in kwargs["headers"]["User-Agent"]


def test_tool_registered_and_dispatches():
    from core import chat_tools
    names = {t["function"]["name"] for t in chat_tools.TOOLS}
    assert "price_history" in names
    with patch("core.price_history.fetch_price_history",
               return_value={"symbol": "1999.F", "last_price": 3630.0}):
        out = chat_tools._run_inner("price_history", {"symbol": "1999.F"})
    assert "1999.F" in out and "3630" in out


def test_empty_symbol_explicit_error():
    out = ph.price_history("  ")
    assert "Помилка" in out and "тікер порожній" in out



def test_compact_breadth_and_rs_fields():
    # 300 daily points rising 1.0 -> 300.0, computed in code, no raw series.
    from datetime import date, timedelta
    start = date(2025, 10, 1)
    pts = []
    for i in range(300):
        d = start + timedelta(days=i)
        pts.append((_ts(d.year, d.month, d.day), float(i + 1)))
    out = ph.parse_chart_payload("SPY", _payload(pts),
                                 now=datetime(2026, 8, 1, tzinfo=timezone.utc))
    assert "closes" not in out and "closes_dates" not in out
    assert out["ma50"] == sum(range(251, 301)) / 50
    assert out["ma200"] == sum(range(101, 301)) / 200
    assert out["above_ma50"] is True and out["above_ma200"] is True
    assert out["ret_1m_pct"] == round((300.0 / 279.0 - 1) * 100, 2)
    assert out["ret_3m_pct"] == round((300.0 / 237.0 - 1) * 100, 2)
    assert out["ret_6m_pct"] == round((300.0 / 174.0 - 1) * 100, 2)
    assert out["warnings"] == []


def test_short_series_null_fields_and_warns():
    pts = [(_ts(2026, 12, 15), 10.0), (_ts(2026, 12, 18), 11.0)]
    out = ph.parse_chart_payload("LULU", _payload(pts), now=NOW)
    assert out["ma50"] is None and out["ma200"] is None
    assert out["above_ma50"] is None and out["above_ma200"] is None
    assert out["ret_1m_pct"] is None and out["ret_6m_pct"] is None
    assert any("200 днів" in w for w in out["warnings"])
