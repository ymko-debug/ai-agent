"""Buy-price thresholds read from Ruslana's Buffett spreadsheet.

The sheet is the source of truth: DCF buy prices (tab "Оцінка — DCF",
row "Ціна купівлі (запас 30% від вартості)", base scenario column B)
and Graham max prices for passing net-nets (tab "Аркуш1", row
"Макс. ціна за Гремом (2/3 NCAV)").

Access is read-only via a Google service account. Credentials come from
the GOOGLE_SERVICE_ACCOUNT_JSON env var (raw JSON or base64 of it) and
live only in the host's environment (Render), never in the repo.
The spreadsheet must be shared (Viewer) with the service account email;
it is NOT made public.

If credentials are absent or the read fails, callers fall back to the
embedded marks in core.prices.DEFAULT_WATCHLIST and status() says so
honestly. Results are cached for SHEET_THRESHOLDS_TTL_SECONDS
(default 3600) so page loads do not hammer the Sheets API.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import re
import time
from datetime import datetime, timezone
from typing import Optional

import httpx

logger = logging.getLogger(__name__)

DEFAULT_SHEET_ID = "1llqx0DxPZP8P4o0GXTJjqwAV5ROk5-w2P9HT0fvngxk"
DCF_TAB = "Оцінка — DCF"
NCAV_TAB = "Аркуш1"
_SCOPES = ["https://www.googleapis.com/auth/spreadsheets.readonly"]

_cache: dict = {"at": 0.0, "entries": None, "error": None}


def _ttl() -> float:
    try:
        return float(os.environ.get("SHEET_THRESHOLDS_TTL_SECONDS", "3600"))
    except ValueError:
        return 3600.0


def _credentials_info() -> Optional[dict]:
    raw = (os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON") or "").strip()
    if not raw:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        try:
            return json.loads(base64.b64decode(raw).decode("utf-8"))
        except Exception:
            logger.warning("GOOGLE_SERVICE_ACCOUNT_JSON is not valid JSON/base64")
            return None


def parse_number(value) -> Optional[float]:
    """Parse sheet numbers: 99.79, '99,79', '$129,86', '1 244,9', '388,00'."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace("\u00a0", " ").replace(" ", "")
    text = text.replace("$", "").replace("€", "").replace("%", "")
    if "," in text and "." in text:
        text = text.replace(".", "").replace(",", ".")
    elif "," in text:
        text = text.replace(",", ".")
    try:
        return float(text)
    except ValueError:
        return None


_CURRENCY_BY_LABEL = {"$": "USD", "€": "EUR", "DKK": "DKK", "£": "GBP",
                      "PLN": "PLN", "¥": "JPY", "₩": "KRW"}
_MARKET_BY_SUFFIX = {".PA": "EU", ".DE": "EU", ".CO": "DK", ".L": "UK",
                     ".WA": "PL", ".T": "JP", ".KS": "KR"}


def _market_for(symbol: str) -> str:
    for suffix, market in _MARKET_BY_SUFFIX.items():
        if symbol.endswith(suffix):
            return market
    return "US"


_DCF_TITLE = re.compile(r"^(.+?)\s*\(([^)]+)\)\s*—\s*оцінка DCF")
_NCAV_TITLE = re.compile(r"^(.+?)\s*\(([A-Z0-9.\-]{1,12})\)(?:\s*—.*)?$")


def _ticker_from(paren: str) -> str:
    # "(TSMC, TSM)" -> TSM; "(MC.PA)" -> MC.PA; "(ROCK-B.CO)" -> ROCK-B.CO
    parts = [p.strip() for p in paren.split(",") if p.strip()]
    return (parts[-1] if parts else "").upper()


def parse_dcf_rows(rows: list[list]) -> list[dict]:
    """Extract thresholds from DCF tab values (columns A:C)."""
    entries, current = [], None
    for row in rows:
        cells = [str(c).strip() if c is not None else "" for c in row] + ["", "", ""]
        label, col_b, col_c = cells[0], cells[1], cells[2]
        m = _DCF_TITLE.match(label)
        if m:
            current = {"name": m.group(1).strip(),
                       "symbol": _ticker_from(m.group(2)),
                       "currency": "USD", "signal": None,
                       "buy_price": None, "note": "DCF (таблиця)"}
            continue
        if current is None:
            continue
        if label.startswith("Ціна акції") or label.startswith("Ціна ADR"):
            suffix = label.rsplit(",", 1)[-1].strip()
            current["currency"] = _CURRENCY_BY_LABEL.get(suffix, suffix or "USD")
        elif label.startswith("Сигнал:"):
            current["signal"] = col_b or None
        elif label.startswith("Ціна купівлі"):
            current["buy_price"] = parse_number(col_b)
            current["buy_price_cautious"] = parse_number(col_c)
            if current["symbol"] and current["buy_price"]:
                current["market"] = _market_for(current["symbol"])
                entries.append(current)
            current = None
    return entries


def parse_ncav_rows(rows: list[list]) -> list[dict]:
    """Extract Graham max prices for net-nets that pass the filter."""
    entries, current = [], None
    for row in rows:
        cells = [str(c).strip() if c is not None else "" for c in row] + ["", "", ""]
        label, col_b, col_c = cells[0], cells[1], cells[2]
        m = _NCAV_TITLE.match(label)
        if m and not label.startswith(("Ціна", "Макс", "Висновок")):
            current = {"name": m.group(1).strip(), "symbol": m.group(2).upper(),
                       "currency": "USD", "signal": None, "buy_price": None,
                       "note": "net-net (таблиця)"}
            continue
        if current is None:
            continue
        if label == "Ціна / NCAV" and col_c:
            current["signal"] = col_c
        elif label.startswith("Макс. ціна за Гремом"):
            current["buy_price"] = parse_number(col_b)
            suffix = label.rsplit(",", 1)[-1].strip()
            current["currency"] = _CURRENCY_BY_LABEL.get(suffix, "USD")
            # Only passing net-nets become watch thresholds; a failed
            # one (Matrix) has a meaningless max price far below market.
            if (current["buy_price"] and current["signal"]
                    and "проходить" in current["signal"]
                    and "не проходить" not in current["signal"]):
                current["market"] = _market_for(current["symbol"])
                entries.append(current)
            current = None
    return entries


def _fetch_values(sheet_id: str, tab: str, token: str) -> list[list]:
    from urllib.parse import quote
    url = (f"https://sheets.googleapis.com/v4/spreadsheets/{sheet_id}"
           f"/values/{quote(tab + '!A1:C1000', safe='')}")
    proxy = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
    verify = os.environ.get("SSL_CERT_FILE") or True
    with httpx.Client(trust_env=False, proxy=proxy, verify=verify,
                      timeout=20) as client:
        resp = client.get(url, headers={"Authorization": f"Bearer {token}"})
    resp.raise_for_status()
    return resp.json().get("values", [])


def _access_token(info: dict) -> str:
    from google.auth.transport.requests import Request
    from google.oauth2 import service_account
    creds = service_account.Credentials.from_service_account_info(
        info, scopes=_SCOPES)
    creds.refresh(Request())
    return creds.token


def fetch_thresholds(force: bool = False) -> Optional[list[dict]]:
    """Threshold entries from the sheet, or None (fallback) on any problem."""
    now = time.time()
    if not force and _cache["entries"] is not None and now - _cache["at"] < _ttl():
        return _cache["entries"]
    info = _credentials_info()
    if info is None:
        _cache.update(at=now, entries=None,
                      error="немає GOOGLE_SERVICE_ACCOUNT_JSON")
        return None
    sheet_id = os.environ.get("BUFFETT_SHEET_ID", DEFAULT_SHEET_ID)
    try:
        token = _access_token(info)
        entries = parse_dcf_rows(_fetch_values(sheet_id, DCF_TAB, token))
        try:
            entries += parse_ncav_rows(_fetch_values(sheet_id, NCAV_TAB, token))
        except Exception as exc:  # NCAV is a bonus; DCF alone still works
            logger.warning("NCAV tab read failed: %s", exc)
        if not entries:
            raise ValueError("таблиця прочитана, але порогів не знайдено")
    except Exception as exc:
        logger.warning("sheet thresholds read failed: %s", exc)
        _cache.update(at=now, entries=None, error=str(exc)[:200])
        return None
    _cache.update(at=now, entries=entries, error=None)
    return entries


def status() -> dict:
    """Honest source status for UI/chat: sheet or embedded fallback."""
    entries = fetch_thresholds()
    if entries:
        return {"source": "sheet", "count": len(entries),
                "fetched_at": datetime.fromtimestamp(
                    _cache["at"], timezone.utc).isoformat(timespec="seconds"),
                "message": f"Пороги з таблиці ({len(entries)} компаній), "
                           f"оновлено {_cache['at'] and datetime.fromtimestamp(_cache['at'], timezone.utc).strftime('%d.%m %H:%M')} UTC."}
    return {"source": "embedded", "count": 0, "fetched_at": None,
            "message": "Пороги вбудовані в код (таблиця ще не підключена: "
                       + (_cache.get("error") or "немає доступу") + ")."}
