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

MARKETS = {"US": "США", "PL": "Польща", "JP": "Японія"}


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
    if not path.exists():
        return []
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning("watchlist load failed: %s", exc)
        return []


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
