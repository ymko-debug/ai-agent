"""Price-watch prototype tests — httpx mocked, no live calls."""
import json
from unittest.mock import MagicMock, patch

import pytest

from core import prices


def _yahoo_payload(price, currency="USD", change=1.5):
    return {"chart": {"result": [{"meta": {
        "regularMarketPrice": price, "currency": currency,
        "regularMarketChangePercent": change}}]}}


def _mock_client(price, currency="USD"):
    resp = MagicMock()
    resp.json.return_value = _yahoo_payload(price, currency)
    resp.raise_for_status.return_value = None
    client = MagicMock()
    client.get.return_value = resp
    client.__enter__.return_value = client
    return MagicMock(return_value=client)


def test_fetch_price_parses_meta():
    with patch.object(prices.httpx, "Client", _mock_client(95.68)):
        q = prices.fetch_price("LULU")
    assert q == {"symbol": "LULU", "price": 95.68,
                 "currency": "USD", "change_percent": 1.5}


def test_fetch_price_failure_returns_none():
    with patch.object(prices.httpx, "Client", side_effect=Exception("down")):
        assert prices.fetch_price("LULU") is None


def test_add_and_remove(tmp_path, monkeypatch):
    monkeypatch.setattr(prices, "DEFAULT_WATCHLIST", [])
    path = tmp_path / "watchlist.json"
    prices.add_entry("Lululemon", "lulu", "US", buy_price=131.89, path=path)
    prices.add_entry("Alior Bank", "ALR.WA", "PL", path=path)
    entries = prices.load_watchlist(path)
    assert [e["symbol"] for e in entries] == ["LULU", "ALR.WA"]
    assert entries[1]["buy_price"] is None
    # re-adding same symbol replaces, not duplicates
    prices.add_entry("Lululemon", "LULU", "US", buy_price=120.0, path=path)
    entries = prices.load_watchlist(path)
    assert len(entries) == 2
    assert entries[-1]["buy_price"] == 120.0  # re-added entry moves to end
    assert prices.remove_entry("ALR.WA", path=path) is True
    assert prices.remove_entry("NOPE", path=path) is False
    assert [e["symbol"] for e in prices.load_watchlist(path)] == ["LULU"]


def test_check_all_status_math(tmp_path, monkeypatch):
    monkeypatch.setattr(prices, "DEFAULT_WATCHLIST", [])
    path = tmp_path / "watchlist.json"
    prices.add_entry("Lululemon", "LULU", "US", buy_price=131.89, path=path)
    prices.add_entry("Adobe", "ADBE", "US", buy_price=280.26, path=path)
    prices.add_entry("Cookpad", "2193.T", "JP", path=path)

    quotes = {"LULU": 95.68, "ADBE": 350.0, "2193.T": 112.0}
    def fake_fetch(symbol):
        return {"symbol": symbol, "price": quotes[symbol],
                "currency": "USD", "change_percent": 0.0}

    with patch.object(prices, "fetch_price", side_effect=fake_fetch):
        result = {e["symbol"]: e for e in prices.check_all(path)}

    # already below buy price
    assert result["LULU"]["below_buy"] is True
    assert result["LULU"]["distance_percent"] == pytest.approx(-27.45, abs=0.1)
    # above buy price
    assert result["ADBE"]["below_buy"] is False
    assert result["ADBE"]["distance_percent"] == pytest.approx(24.9, abs=0.1)
    # no target: price only
    assert result["2193.T"]["below_buy"] is None
    assert result["2193.T"]["last_price"] == 112.0
    # persisted
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert all(e["last_checked"] for e in saved)
