"""Price watch (prototype).

Fetches quotes from Yahoo Finance's public chart API (unofficial, no key)
and stores the user's watchlist in a JSON file in the repo root.
Prototype storage: watchlist.json — move to the database if this graduates.
Chat commands can be layered on top of add_entry/remove_entry/check_all.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import httpx

logger = logging.getLogger(__name__)

WATCHLIST_PATH = Path(__file__).resolve().parent.parent / "watchlist.json"
YAHOO_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}

MARKETS = {"US": "США", "PL": "Польща", "JP": "Японія", "EU": "Європа", "UK": "Британія", "KR": "Корея", "DK": "Данія"}

# Seeded 14.12.2026: buy prices from DCF or quick estimate (note says which).
# Merged into watchlist on load so a redeploy never loses the marks.
DEFAULT_WATCHLIST = [{'name': 'Lululemon', 'symbol': 'LULU', 'market': 'US', 'buy_price': 131.89, 'currency': 'USD', 'note': 'DCF', 'last_price': None, 'last_checked': None, 'alerted_below': False}, {'name': 'Adobe', 'symbol': 'ADBE', 'market': 'US', 'buy_price': 280.26, 'currency': 'USD', 'note': 'DCF', 'last_price': None, 'last_checked': None, 'alerted_below': False}, {'name': 'Nvidia', 'symbol': 'NVDA', 'market': 'US', 'buy_price': 99.79, 'currency': 'USD', 'note': 'DCF', 'last_price': None, 'last_checked': None, 'alerted_below': False}, {'name': 'Alphabet', 'symbol': 'GOOGL', 'market': 'US', 'buy_price': 223.72, 'currency': 'USD', 'note': 'DCF', 'last_price': None, 'last_checked': None, 'alerted_below': False}, {'name': 'LVMH', 'symbol': 'MC.PA', 'market': 'EU', 'buy_price': 274.28, 'currency': 'EUR', 'note': 'DCF', 'last_price': None, 'last_checked': None, 'alerted_below': False}, {'name': 'Texas Instruments', 'symbol': 'TXN', 'market': 'US', 'buy_price': 93.58, 'currency': 'USD', 'note': 'DCF', 'last_price': None, 'last_checked': None, 'alerted_below': False}, {'name': 'Rockwool', 'symbol': 'ROCK-B.CO', 'market': 'DK', 'buy_price': 147.84, 'currency': 'DKK', 'note': 'DCF', 'last_price': None, 'last_checked': None, 'alerted_below': False}, {'name': 'TSMC', 'symbol': 'TSM', 'market': 'US', 'buy_price': 306.8, 'currency': 'USD', 'note': 'DCF', 'last_price': None, 'last_checked': None, 'alerted_below': False}, {'name': 'Meta', 'symbol': 'META', 'market': 'US', 'buy_price': 403.07, 'currency': 'USD', 'note': 'DCF', 'last_price': None, 'last_checked': None, 'alerted_below': False}, {'name': 'PayPal', 'symbol': 'PYPL', 'market': 'US', 'buy_price': 51, 'currency': 'USD', 'note': 'quick estimate 14.12.2026', 'last_price': None, 'last_checked': None, 'alerted_below': False}, {'name': 'UnitedHealth', 'symbol': 'UNH', 'market': 'US', 'buy_price': 310, 'currency': 'USD', 'note': 'quick estimate 14.12.2026', 'last_price': None, 'last_checked': None, 'alerted_below': False}, {'name': 'BNP Paribas', 'symbol': 'BNP.PA', 'market': 'EU', 'buy_price': 82, 'currency': 'EUR', 'note': 'quick estimate 14.12.2026', 'last_price': None, 'last_checked': None, 'alerted_below': False}, {'name': 'Diageo', 'symbol': 'DGE.L', 'market': 'UK', 'buy_price': 1700, 'currency': 'GBp', 'note': 'quick estimate 14.12.2026', 'last_price': None, 'last_checked': None, 'alerted_below': False}, {'name': 'Alior Bank', 'symbol': 'ALR.WA', 'market': 'PL', 'buy_price': 104, 'currency': 'PLN', 'note': 'quick estimate 14.12.2026', 'last_price': None, 'last_checked': None, 'alerted_below': False}, {'name': 'Broadcom', 'symbol': 'AVGO', 'market': 'US', 'buy_price': 274, 'currency': 'USD', 'note': 'quick estimate 14.12.2026', 'last_price': None, 'last_checked': None, 'alerted_below': False}, {'name': 'Old National', 'symbol': 'ONB', 'market': 'US', 'buy_price': 16.4, 'currency': 'USD', 'note': 'quick estimate 14.12.2026', 'last_price': None, 'last_checked': None, 'alerted_below': False}, {'name': 'Mattel', 'symbol': 'MAT', 'market': 'US', 'buy_price': 10.9, 'currency': 'USD', 'note': 'quick estimate 14.12.2026', 'last_price': None, 'last_checked': None, 'alerted_below': False}, {'name': 'Sanrio', 'symbol': '8136.T', 'market': 'JP', 'buy_price': 774, 'currency': 'JPY', 'note': 'quick estimate 14.12.2026', 'last_price': None, 'last_checked': None, 'alerted_below': False}, {'name': 'First BanCorp', 'symbol': 'FBP', 'market': 'US', 'buy_price': 16.2, 'currency': 'USD', 'note': 'quick estimate 14.12.2026', 'last_price': None, 'last_checked': None, 'alerted_below': False}, {'name': 'NatWest', 'symbol': 'NWG.L', 'market': 'UK', 'buy_price': 427, 'currency': 'GBp', 'note': 'quick estimate 14.12.2026', 'last_price': None, 'last_checked': None, 'alerted_below': False}, {'name': 'Nike', 'symbol': 'NKE', 'market': 'US', 'buy_price': 23.5, 'currency': 'USD', 'note': 'quick estimate 14.12.2026', 'last_price': None, 'last_checked': None, 'alerted_below': False}, {'name': 'Lockheed Martin', 'symbol': 'LMT', 'market': 'US', 'buy_price': 406, 'currency': 'USD', 'note': 'quick estimate 14.12.2026', 'last_price': None, 'last_checked': None, 'alerted_below': False}, {'name': 'U.S. Bancorp', 'symbol': 'USB', 'market': 'US', 'buy_price': 32.9, 'currency': 'USD', 'note': 'quick estimate 14.12.2026', 'last_price': None, 'last_checked': None, 'alerted_below': False}, {'name': 'Amazon', 'symbol': 'AMZN', 'market': 'US', 'buy_price': 160, 'currency': 'USD', 'note': 'quick estimate 14.12.2026', 'last_price': None, 'last_checked': None, 'alerted_below': False}, {'name': 'Infineon', 'symbol': 'IFX.DE', 'market': 'EU', 'buy_price': 28.1, 'currency': 'EUR', 'note': 'quick estimate 14.12.2026', 'last_price': None, 'last_checked': None, 'alerted_below': False}, {'name': 'Analog Devices', 'symbol': 'ADI', 'market': 'US', 'buy_price': 203, 'currency': 'USD', 'note': 'quick estimate 14.12.2026', 'last_price': None, 'last_checked': None, 'alerted_below': False}, {'name': 'Capital One', 'symbol': 'COF', 'market': 'US', 'buy_price': 101, 'currency': 'USD', 'note': 'quick estimate 14.12.2026', 'last_price': None, 'last_checked': None, 'alerted_below': False}, {'name': 'STMicroelectronics', 'symbol': 'STMPA.PA', 'market': 'EU', 'buy_price': 22.8, 'currency': 'EUR', 'note': 'quick estimate 14.12.2026', 'last_price': None, 'last_checked': None, 'alerted_below': False}, {'name': 'Smurfit Westrock', 'symbol': 'SW', 'market': 'US', 'buy_price': 22.8, 'currency': 'USD', 'note': 'quick estimate 14.12.2026', 'last_price': None, 'last_checked': None, 'alerted_below': False}, {'name': 'SK Hynix', 'symbol': '000660.KS', 'market': 'KR', 'buy_price': 630000, 'currency': 'KRW', 'note': 'quick estimate 14.12.2026', 'last_price': None, 'last_checked': None, 'alerted_below': False}, {'name': 'Procter & Gamble', 'symbol': 'PG', 'market': 'US', 'buy_price': 88, 'currency': 'USD', 'note': 'quick estimate 14.12.2026', 'last_price': None, 'last_checked': None, 'alerted_below': False}, {'name': 'Bandai Namco', 'symbol': '7832.T', 'market': 'JP', 'buy_price': 3332, 'currency': 'JPY', 'note': 'quick estimate 14.12.2026', 'last_price': None, 'last_checked': None, 'alerted_below': False}]


def fetch_price(symbol: str) -> Optional[dict]:
    """Return {symbol, price, currency, change_percent} or None on failure."""
    try:
        # trust_env=False + explicit proxy: some environments set a NO_PROXY
        # value httpx cannot parse, which would break every request.
        import os
        proxy = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
        verify = os.environ.get("SSL_CERT_FILE") or True
        with httpx.Client(trust_env=False, proxy=proxy, verify=verify,
                          timeout=15) as client:
            resp = client.get(
                YAHOO_URL.format(symbol=symbol),
                params={"interval": "1d", "range": "5d"},
                headers=_HEADERS,
            )
        resp.raise_for_status()
        meta = resp.json()["chart"]["result"][0]["meta"]
        price = meta.get("regularMarketPrice")
        if price is None:
            return None
        return {
            "symbol": symbol,
            "price": float(price),
            "currency": meta.get("currency", ""),
            "change_percent": meta.get("regularMarketChangePercent"),
        }
    except Exception as exc:  # network, HTTP, malformed JSON — all non-fatal
        logger.warning("fetch_price(%s) failed: %s", symbol, exc)
        return None


def load_watchlist(path: Path = WATCHLIST_PATH) -> list[dict]:
    entries = []
    if path.exists():
        try:
            entries = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            logger.warning("watchlist load failed: %s", exc)
    have = {e.get("symbol") for e in entries}
    for d in DEFAULT_WATCHLIST:
        if d["symbol"] not in have:
            entries.append(dict(d))
    return entries


def save_watchlist(entries: list[dict], path: Path = WATCHLIST_PATH) -> None:
    path.write_text(json.dumps(entries, ensure_ascii=False, indent=2), encoding="utf-8")


def add_entry(name: str, symbol: str, market: str,
              buy_price: Optional[float] = None, currency: str = "",
              note: str = "", path: Path = WATCHLIST_PATH) -> dict:
    entries = load_watchlist(path)
    entry = {
        "name": name.strip(),
        "symbol": symbol.strip().upper(),
        "market": market,
        "buy_price": buy_price,
        "currency": currency,
        "note": note,
        "last_price": None,
        "last_checked": None,
        "alerted_below": False,
    }
    entries = [e for e in entries if e["symbol"] != entry["symbol"]]
    entries.append(entry)
    save_watchlist(entries, path)
    return entry


def remove_entry(symbol: str, path: Path = WATCHLIST_PATH) -> bool:
    entries = load_watchlist(path)
    kept = [e for e in entries if e["symbol"] != symbol.strip().upper()]
    if len(kept) == len(entries):
        return False
    save_watchlist(kept, path)
    return True


def status_for(entry: dict) -> dict:
    """Compute display status from stored last_price vs buy_price."""
    price, buy = entry.get("last_price"), entry.get("buy_price")
    if price is None:
        return {"below_buy": None, "distance_percent": None}
    if not buy:
        return {"below_buy": None, "distance_percent": None}
    return {
        "below_buy": price <= buy,
        "distance_percent": (price - buy) / buy * 100,
    }


def check_all(path: Path = WATCHLIST_PATH) -> list[dict]:
    """Fetch fresh prices for every entry, persist, return entries with status."""
    entries = load_watchlist(path)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for entry in entries:
        quote = fetch_price(entry["symbol"])
        if quote:
            entry["last_price"] = quote["price"]
            if quote["currency"]:
                entry["currency"] = quote["currency"]
            entry["change_percent"] = quote["change_percent"]
            entry["last_checked"] = now
            st = status_for(entry)
            # One alert when crossing below; re-arm when back above.
            if st["below_buy"] is False:
                entry["alerted_below"] = False
    save_watchlist(entries, path)
    return [dict(e, **status_for(e)) for e in entries]
