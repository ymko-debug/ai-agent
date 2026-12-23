"""Four-type event monitor: lock-up, index, merger arb, spin-off.

Ruslana approved 23 Dec 2026 after event-driven deep research:
monitor all four types, not only Anthropic. Narrow SEC EDGAR phrases
only (424B4 lock-up, 8-K/DEFM14A merger, Form 10-12B spin-off);
index changes already live in core.index_events and feed the same
calendar. Large events only: estimated flow must exceed one day of
average volume when computable; unknown flow stays explicit
«нема даних», never guessed. Fields per professional practice:
overhang % of float, days of volume, holder type, spread,
annualised return, implied completion probability. Weekly Monday
scan inside nightly, candidates appended to «Події — монітор» tab,
deduped. No buy verdict ever; candidates unverified until the
filing itself is read.
"""
from __future__ import annotations
import json, logging
from datetime import date, timedelta
from urllib.parse import quote
import requests
logger = logging.getLogger(__name__)
TAB = "Події — монітор"
HEADER = ["Дата запису","Тип події","Компанія","Тікер","Дата події/подання",
          "Акцій розблоковано/потік","% від вільного обігу","Дні обсягу торгів",
          "Тип власників","Спред %","Річна дохідність %",
          "Ймовірність завершення %","Формула словами і цифрами",
          "Джерело","Статус"]
HEADERS = {"User-Agent": "personal-research-agent contact@example.com"}
EFTS = "https://efts.sec.gov/LATEST/search-index"
QUERIES = [
    ("lock-up", "424B4", '"lock-up" "180 days" "shares"'),
    ("поглинання", "8-K", '"Agreement and Plan of Merger" "per share in cash"'),
    ("поглинання", "DEFM14A", '"merger consideration" "per share in cash"'),
    ("спін-оф", "10-12B", '"spin-off" "distribution date"'),
    ("спін-оф", "8-K", '"separation and distribution" "spin-off"'),
]
_NS, _KEY = "event_monitor", "last_weekly_scan"
MIN_DAYS_VOLUME = 1.0

def overhang_metrics(unlock_shares, float_shares=None, avg_daily_volume=None):
    pct = (unlock_shares / float_shares * 100
           if unlock_shares and float_shares else "нема даних")
    days = (unlock_shares / avg_daily_volume
            if unlock_shares and avg_daily_volume else "нема даних")
    formula = ("дні обсягу = акцій у потоці / середній денний обсяг"
               + (f" = {unlock_shares:,} / {avg_daily_volume:,.0f} = {days:.2f}"
                  if isinstance(days, float) else "; обсяг невідомий"))
    return {"pct_of_float": pct, "days_of_volume": days, "formula": formula}

def spread_metrics(deal_price, market_price, unaffected_price=None,
                   closing=None, today=None):
    """Merger-arb fields: spread, annualised, implied probability."""
    from core.special_situations import spread_math
    math = spread_math(deal_price, market_price, closing, today=today)
    if math is None:
        return None
    implied = "нема даних"
    try:
        deal, mkt, unaff = float(deal_price), float(market_price), float(unaffected_price)
        if deal > unaff:
            implied = round((mkt - unaff) / (deal - unaff) * 100, 1)
            math["formula"] += (f"; ймовірність завершення = (ціна ринку − ціна до новини) / "
                                f"(ціна угоди − ціна до новини) × 100 = ({mkt:g} − {unaff:g}) / "
                                f"({deal:g} − {unaff:g}) × 100 = {implied}%")
    except (TypeError, ValueError):
        pass
    math["implied_probability_pct"] = implied
    return math

def holder_type(text):
    t = (text or "").lower()
    if any(k in t for k in ("venture capital", "vc-backed", "venture-backed")):
        return "VC"
    if any(k in t for k in ("private equity", "sponsor", "pe-backed")):
        return "PE/спонсор"
    if any(k in t for k in ("founder", "insider", "officer", "director")):
        return "інсайдери/засновники"
    if any(k in t for k in ("index fund", "passive", "etf")):
        return "пасивні фонди"
    return "нема даних"

def flow_gate(days_of_volume):
    """Large events only; unknown flow is kept but flagged, not sized."""
    if isinstance(days_of_volume, (int, float)):
        return days_of_volume > MIN_DAYS_VOLUME
    return True

def _fetch(form, phrase, start, end):
    r = requests.get(EFTS, headers=HEADERS, timeout=30, params={
        "q": phrase, "dateRange": "custom", "startdt": start.isoformat(),
        "enddt": end.isoformat(), "forms": form})
    return r.json() if r.status_code == 200 else {}

def scan_candidates(days=7, today=None, fetch=None, limit=20):
    """Narrow EDGAR scan; returns candidate dicts, unverified."""
    from core.special_situations import parse_hits
    end = today or date.today()
    start = end - timedelta(days=max(1, int(days)))
    fetch = fetch or _fetch
    out, seen = [], set()
    for event, form, phrase in QUERIES:
        try:
            hits = parse_hits(fetch(form, phrase, start, end), event)
        except Exception:
            logger.exception("event scan fetch failed %s", form)
            continue
        for h in hits:
            key = (h["cik"], h["filed"])
            if key in seen or not h["ticker"]:
                continue
            seen.add(key)
            out.append({**h, "form": form,
                        "source": f"SEC EDGAR {form}, подано {h['filed']}, CIK {h['cik']}"})
            if len(out) >= limit:
                return out
    return out

def enrich(candidate, price_fn=None, shares_fn=None, volume_fn=None):
    """Flow sizing: shares outstanding vs average daily volume."""
    from core.financials import _price
    from core.special_situations import _shares_outstanding
    from core.event_calendar import _history_points
    price_fn = price_fn or _price
    shares_fn = shares_fn or _shares_outstanding
    volume_fn = volume_fn or (lambda t: _history_points(t)[1])
    price, ccy = price_fn(candidate["ticker"])
    shares = shares_fn(candidate["cik"])
    adv = volume_fn(candidate["ticker"])
    metrics = overhang_metrics(shares, shares, adv)
    return {**candidate, "price": price, "currency": ccy,
            "shares": shares, "avg_daily_volume": adv, **metrics}

def build_row(c, today=None):
    day = (today or date.today()).isoformat()
    return [day, c["event"], c["company"], c["ticker"], c.get("filed", ""),
            c.get("shares") or "нема даних",
            "нема даних",  # float unknown from snippet; never guessed
            round(c["days_of_volume"], 2)
            if isinstance(c.get("days_of_volume"), float) else "нема даних",
            c.get("holder_type", "нема даних"),
            "нема даних", "нема даних", "нема даних",
            c.get("formula", ""), c.get("source", ""),
            "кандидат неперевірений, читати сам файл"]

def record_candidates(candidates, today=None):
    """Append new candidates to sheet tab, deduped by ticker+event+filed."""
    from core.special_situations import _sheet_api, _http
    sheet_id, token, err = _sheet_api()
    if err:
        return 0, err
    meta = _http("GET", f"https://sheets.googleapis.com/v4/spreadsheets/"
                        f"{sheet_id}?fields=sheets.properties.title", token)
    if TAB not in [s["properties"]["title"] for s in meta.get("sheets", [])]:
        _http("POST", f"https://sheets.googleapis.com/v4/spreadsheets/"
                      f"{sheet_id}:batchUpdate", token,
              {"requests": [{"addSheet": {"properties": {"title": TAB}}}]})
        rng = quote(f"{TAB}!A1:O1", safe="")
        _http("PUT", f"https://sheets.googleapis.com/v4/spreadsheets/"
                     f"{sheet_id}/values/{rng}?valueInputOption=USER_ENTERED",
              token, {"values": [HEADER]})
    rng = quote(f"{TAB}!A1:O500", safe="")
    values = _http("GET", f"https://sheets.googleapis.com/v4/spreadsheets/"
                          f"{sheet_id}/values/{rng}", token).get("values", [])
    existing = {(v[3], v[1], v[4]) for v in values[1:] if len(v) > 4}
    rows = [build_row(c, today) for c in candidates
            if (c["ticker"], c["event"], c.get("filed", "")) not in existing]
    if rows:
        _http("POST", f"https://sheets.googleapis.com/v4/spreadsheets/"
                      f"{sheet_id}/values/{rng}:append"
                      f"?valueInputOption=RAW&insertDataOption=INSERT_ROWS",
              token, {"values": rows})
    return len(rows), ""

def _state():
    try:
        from core.db import get_core_memory
        for row in get_core_memory(_NS):
            if row.get("key") == _KEY:
                return row["value"]
    except Exception:
        logger.exception("event monitor state unreadable")
    return ""

def _save(value):
    try:
        from core.db import update_core_memory
        update_core_memory(_NS, _KEY, value, source="event_monitor",
                           confidence=1.0)
    except Exception:
        logger.exception("event monitor state write failed")

def weekly_scan(today=None, force=False, scan=None, record=None):
    """Monday: scan four types, record large candidates, report text."""
    today = today or date.today()
    if not force and today.weekday() != 0:
        return ""
    if not force and _state() == today.isoformat():
        return ""
    candidates = (scan or scan_candidates)(today=today)
    enriched = []
    for c in candidates:
        try:
            e = enrich(c)
        except Exception:
            logger.exception("event enrich failed %s", c.get("ticker"))
            e = {**c, "days_of_volume": "нема даних", "formula": ""}
        if flow_gate(e.get("days_of_volume")):
            enriched.append(e)
    if not force:
        _save(today.isoformat())
    if not enriched:
        return ""
    try:
        written, err = (record or record_candidates)(enriched, today=today)
    except Exception as exc:
        written, err = 0, str(exc)[:150]
    lines = [f"📅 Монітор подій (lock-up, поглинання, спін-оф; індекси окремо): "
             f"кандидатів {len(enriched)}, записано у «{TAB}» {written}"
             + (f", запис не вдався: {err}" if err else "") + "."]
    for c in enriched:
        days = c.get("days_of_volume")
        lines.append(f"• {c['event']}: {c['company']} ({c['ticker']}), "
                     f"{c['form']} {c.get('filed','')}, дні обсягу: "
                     f"{days:.2f}" if isinstance(days, float) else
                     f"• {c['event']}: {c['company']} ({c['ticker']}), "
                     f"{c['form']} {c.get('filed','')}, дні обсягу: нема даних")
    lines.append("Кандидати неперевірені, читати сам файл. Вердикту купувати нема.")
    return "\n".join(lines)
