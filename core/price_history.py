"""Price history + dividends from Yahoo Finance chart API (unofficial, no key).

One request, range=2y: daily closes, dividend events, split events.
Yahoo closes are already split-adjusted, so we never adjust them again;
dividends are reported with the amounts Yahoo gives. Every figure carries
its date; missing data is an explicit error, never invented zeros.
"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta, timezone

import httpx

logger = logging.getLogger(__name__)

YAHOO_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}


def _local_date(ts: int, gmtoffset: int):
    return datetime.fromtimestamp(ts + gmtoffset, tz=timezone.utc).date()


def parse_chart_payload(symbol: str, payload: dict, now: datetime | None = None) -> dict:
    """Parse one Yahoo chart payload into the tool result. Raises ValueError
    with a plain reason when there is no usable data."""
    now = now or datetime.now(timezone.utc)
    chart = (payload or {}).get("chart") or {}
    if chart.get("error"):
        raise ValueError(f"даних нема по тікеру {symbol}: {chart['error']}")
    results = chart.get("result") or []
    if not results:
        raise ValueError(f"даних нема по тікеру {symbol}: порожня відповідь Yahoo")
    result = results[0] or {}
    meta = result.get("meta") or {}
    gmtoffset = int(meta.get("gmtoffset") or 0)
    timestamps = result.get("timestamp") or []
    quote = ((result.get("indicators") or {}).get("quote") or [{}])[0] or {}
    closes = quote.get("close") or []
    if len(timestamps) != len(closes):
        raise ValueError(
            f"даних нема по тікеру {symbol}: timestamps ({len(timestamps)}) "
            f"і close ({len(closes)}) різної довжини, цифрам не вірю")
    points = [(_local_date(int(ts), gmtoffset), float(c))
              for ts, c in zip(timestamps, closes) if c is not None]
    if not points:
        raise ValueError(f"даних нема по тікеру {symbol}: жодного закриття за 2 роки")
    points.sort()
    last_date, last_price = points[-1]
    year_ago = last_date - timedelta(days=365)
    last_year = [p for p in points if p[0] >= year_ago]

    def extremes(pts):
        lo = min(pts, key=lambda p: p[1])
        hi = max(pts, key=lambda p: p[1])
        return {"min": lo[1], "min_date": lo[0].isoformat(),
                "max": hi[1], "max_date": hi[0].isoformat()}

    ext_1y, ext_2y = extremes(last_year), extremes(points)
    # Self-check: the 2y window must encompass the 1y window.
    if ext_2y["max"] < ext_1y["max"] or ext_2y["min"] > ext_1y["min"]:
        raise ValueError(f"самоперевірка не пройшла по тікеру {symbol}: "
                         "2 роки не охоплюють 1 рік, цифрам не вірю")

    events = result.get("events") or {}
    dividends = []
    for ev in (events.get("dividends") or {}).values():
        if ev.get("amount") is None or ev.get("date") is None:
            continue
        dividends.append({
            "date": _local_date(int(ev["date"]), gmtoffset).isoformat(),
            "amount": float(ev["amount"])})
    dividends.sort(key=lambda d: d["date"])
    splits = []
    for ev in (events.get("splits") or {}).values():
        if ev.get("date") is None:
            continue
        ratio = ev.get("splitRatio") or (
            f"{ev.get('numerator')}:{ev.get('denominator')}"
            if ev.get("numerator") and ev.get("denominator") else None)
        splits.append({
            "date": _local_date(int(ev["date"]), gmtoffset).isoformat(),
            "ratio": ratio})
    splits.sort(key=lambda s: s["date"])

    warnings = []
    age_days = (now.date() - last_date).days
    if age_days > 7:
        warnings.append(f"старі дані: останнє закриття {last_date.isoformat()}, "
                        f"йому {age_days} днів")
    # Compact breadth / relative-strength fields computed in code, so the
    # model never averages raw closes itself (50 tickers x 260 closes would
    # flood its context and invite arithmetic errors). Breadth: last close
    # vs its 50/200-day average on a fixed sample. Sector RS: sector ETF
    # return minus SPY return over 1/3/6 months (~21/63/126 trading days).
    # Too few points -> field is None plus a warning, never a short average
    # passed off as a full one.
    closes_only = [c for _, c in points]

    def _ma(days):
        if len(closes_only) < days:
            warnings.append(f"середню за {days} днів не порахувати чесно: "
                            f"лише {len(closes_only)} торгових днів")
            return None
        return round(sum(closes_only[-days:]) / days, 4)

    def _ret_pct(trading_days):
        if len(closes_only) < trading_days + 1:
            warnings.append(f"прибуток за {trading_days} торгових днів не "
                            f"порахувати чесно: лише {len(closes_only)} днів")
            return None
        return round((closes_only[-1] / closes_only[-trading_days - 1] - 1) * 100, 2)

    ma50, ma200 = _ma(50), _ma(200)
    return {
        "symbol": symbol,
        "currency": meta.get("currency", ""),
        "last_price": last_price,
        "last_date": last_date.isoformat(),
        "ma50": ma50,
        "ma200": ma200,
        "above_ma50": None if ma50 is None else last_price > ma50,
        "above_ma200": None if ma200 is None else last_price > ma200,
        "ret_1m_pct": _ret_pct(21),
        "ret_3m_pct": _ret_pct(63),
        "ret_6m_pct": _ret_pct(126),
        "range_1y": ext_1y,
        "range_2y": ext_2y,
        "dividends": dividends,
        "splits": splits,
        "trading_days": len(points),
        "source": "Yahoo Finance chart, range=2y, interval=1d, events=div,split; "
                  "ціни закриття Yahoo коригує на спліти",
        "requested_at": now.isoformat(timespec="seconds"),
        "warnings": warnings,
    }


def fetch_price_history(symbol: str) -> dict:
    """Live fetch. Raises ValueError/RuntimeError with a plain reason."""
    sym = (symbol or "").strip().upper()
    if not sym:
        raise ValueError("тікер порожній: передай тікер з біржею, наприклад 1999.F")
    proxy = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
    verify = os.environ.get("SSL_CERT_FILE") or True
    try:
        with httpx.Client(trust_env=False, proxy=proxy, verify=verify,
                          timeout=15) as client:
            resp = client.get(
                YAHOO_URL.format(symbol=sym),
                params={"range": "2y", "interval": "1d", "events": "div,split"},
                headers=_HEADERS)
        resp.raise_for_status()
        payload = resp.json()
    except Exception as exc:
        raise RuntimeError(f"Yahoo не відповів по тікеру {sym}: {exc}") from exc
    return parse_chart_payload(sym, payload)


def price_history(symbol: str) -> str:
    """Tool entry point: JSON text for the model, or an explicit error."""
    try:
        return json.dumps(fetch_price_history(symbol), ensure_ascii=False, indent=1)
    except (ValueError, RuntimeError) as exc:
        logger.warning("price_history(%s) failed: %s", symbol, exc)
        return f"Помилка історії цін: {exc}. Цифри не вигадуй, скажи Руслані чесно."
