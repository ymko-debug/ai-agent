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
import json, logging, re
from datetime import date, timedelta
from urllib.parse import quote
import requests
logger = logging.getLogger(__name__)
TAB = "Події — монітор"
HEADER = ["Дата запису","Тип події","Компанія","Тікер","Дата події/подання",
          "Акцій розблоковано/потік","% від вільного обігу","Дні обсягу торгів",
          "Тип власників","Спред %","Річна дохідність %",
          "Ймовірність завершення %","Формула словами і цифрами",
          "Джерело","Статус","Дата закриття","Умови/антимонопольні",
          "Фінансування","Ціна до оголошення","Ліквідність $/день",
          "Падіння при зриві %","Очікувана вартість %",
          "Річна очікувана вартість %"]
# Advanced journal columns (2 Jan 2027) appended after the monitor
# fields; old rows keep their meaning, new rows carry the full
# forecast fixed at discovery. Width: 23 + 17 = 40 columns (AN).
from core.advanced_events import JOURNAL_FIELDS as _JOURNAL_FIELDS
HEADER = HEADER + _JOURNAL_FIELDS
_LAST_COL = "AN"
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
# Spread bounds live in one place (special_situations): outside
# -20%..+50% is a reading/data error, never published.
from core.special_situations import SPREAD_MIN_PCT, SPREAD_MAX_PCT


def _parse_hits(payload, event_type):
    out, seen = [], set()
    for hit in (payload or {}).get("hits", {}).get("hits", []):
        src = hit.get("_source", {})
        names, ciks = src.get("display_names") or [], src.get("ciks") or []
        if not names or not ciks or ciks[0] in seen:
            continue
        seen.add(ciks[0])
        m = re.search(r"\(([A-Z][A-Z0-9.\-]{0,9})\)\s*\(CIK", names[0])
        doc = str(hit.get("_id", "")).split(":", 1)
        out.append({"company": re.sub(r"\s*\(.*$", "", names[0]).strip(),
                    "ticker": m.group(1) if m else "",
                    "cik": str(ciks[0]).lstrip("0"), "event": event_type,
                    "filed": src.get("file_date", ""),
                    "form": src.get("form", ""),
                    "accession": src.get("adsh") or (doc[0] if doc else ""),
                    "filename": doc[1] if len(doc) > 1 else ""})
    return out

def filing_url(c):
    if not c.get("accession") or not c.get("filename"):
        return ""
    return (f"https://www.sec.gov/Archives/edgar/data/{int(c['cik'])}/"
            f"{c['accession'].replace('-', '')}/{c['filename']}")

def fetch_filing_text(c):
    url = filing_url(c)
    if not url:
        return ""
    try:
        r = requests.get(url, headers=HEADERS, timeout=30)
        if r.status_code != 200:
            return ""
        text = re.sub(r"<[^>]+>", " ", r.text)
        return re.sub(r"\s+", " ", text)
    except Exception:
        return ""

def parse_locked_shares(text):
    """Locked (forced-supply) shares from prospectus lock-up section."""
    t = text or ""
    pats = [r"([\d,]{5,}) shares[^.]{0,120}subject to (?:the )?lock-up",
            r"lock-up[^.]{0,160}?([\d,]{5,}) shares",
            r"([\d,]{5,}) shares[^.]{0,120}will be subject to",
            r"([\d,]{5,}) (?:ordinary |common )?shares[^.]{0,160}subject to[^.]{0,80}lock",
            r"([\d,]{5,}) (?:ordinary |common )?shares subject to"]
    for pat in pats:
        m = re.search(pat, t, re.I)
        if m:
            return int(m.group(1).replace(",", ""))
    return None

def lockup_expiry(filed, days=180):
    try:
        return (date.fromisoformat(str(filed)[:10]) + timedelta(days=days)).isoformat()
    except ValueError:
        return "нема даних"

def parse_deal_price(text):
    t = text or ""
    # Explicit cash-per-share only (23 Dec: SWKS spread -58.6% came from
    # a generic $ amount). No bare "cash consideration of $X", no
    # "merger consideration ... $X" guessing.
    pats = [r"\$\s*([\d]+(?:\.\d{1,4})?) per share in cash",
            r"\$\s*([\d]+(?:\.\d{1,4})?) in cash per share",
            r"\$\s*([\d]+(?:\.\d{1,4})?) cash per share",
            r"cash consideration of \$\s*([\d]+(?:\.\d{1,4})?) per share"]
    for pat in pats:
        m = re.search(pat, t, re.I)
        if m:
            return float(m.group(1))
    return None

def parse_closing(text):
    """Explicit outside/expected closing date only; quarters not guessed."""
    t = text or ""
    months = {m: i + 1 for i, m in enumerate(
        ["january","february","march","april","may","june","july",
         "august","september","october","november","december"])}
    m = re.search(r"(?:outside date|termination date|expected to close|expected closing|anticipated closing|closing is expected)[^.]{0,160}?"
                  r"(January|February|March|April|May|June|July|August|"
                  r"September|October|November|December) (\d{1,2}), (20\d\d)",
                  t, re.I)
    if m:
        return date(int(m.group(3)), months[m.group(1).lower()],
                    int(m.group(2))).isoformat()
    return None

def parse_conditions(text):
    """Decision fields from DEFM14A/8-K text; explicit phrases only."""
    t=text or ""; low=t.lower(); out=[]
    if "hart-scott-rodino" in low or "hsr act" in low or "antitrust" in low:
        out.append("антимонопольне схвалення (HSR)")
    if "stockholder approval" in low or "shareholder approval" in low or "stockholders approve" in low:
        out.append("голосування акціонерів")
    if "regulatory approval" in low or "governmental approval" in low:
        out.append("регуляторне схвалення")
    if "no financing condition" in low or "not subject to a financing condition" in low:
        out.append("без умови фінансування")
    m=re.search(r"(?:reverse termination fee|termination fee)[^.]{0,80}?\$\s*([\d,]+(?:\.\d+)?)\s*(million|billion)?",t,re.I)
    if m: out.append(f"штраф за зрив ${m.group(1)} {m.group(2) or ''}".strip())
    return "; ".join(out) if out else "нема даних"

def parse_financing(text):
    t=text or ""; low=t.lower()
    if "no financing condition" in low or "not subject to a financing condition" in low:
        return "фінансування не є умовою закриття"
    if "committed financing" in low or "debt commitment letter" in low or "committed debt financing" in low:
        return "є зобов'язання фінансування (commitment letter)"
    if "cash on hand" in low or "available cash" in low:
        return "готівка покупця (cash on hand)"
    if "financing condition" in low:
        return "є умова фінансування — ризик"
    return "нема даних"

def decision_metrics(deal, market, unaffected, closing=None, today=None, adv=None):
    """Expected value: p*upside+(1-p)*downside, p implied by market.
    Downside = fall to unaffected price. Annualised by days to closing."""
    out={"downside_pct":"нема даних","expected_value_pct":"нема даних",
         "annualized_ev_pct":"нема даних","liquidity_usd_day":"нема даних",
         "formula":""}
    try:
        deal,market,unaff=float(deal),float(market),float(unaffected)
    except (TypeError,ValueError):
        out["formula"]="очікувана вартість: нема даних, нема ціни до оголошення"; return out
    if not (deal>unaff>0 and market>0):
        out["formula"]="очікувана вартість: нема даних, ціна угоди не вище ціни до оголошення"; return out
    p=(market-unaff)/(deal-unaff); upside=(deal-market)/market*100
    downside=(unaff-market)/market*100
    ev=p*upside+(1-p)*downside
    out.update(downside_pct=round(downside,2),expected_value_pct=round(ev,2),
        implied_probability_pct=round(p*100,1))
    f=(f"падіння при зриві = (ціна до оголошення − ринок)/ринок×100 = "
       f"({unaff:g} − {market:g})/{market:g}×100 = {downside:.2f}%; "
       f"очікувана вартість = ймовірність×спред + (1−ймовірність)×падіння = "
       f"{p:.3f}×{upside:.2f}% + {1-p:.3f}×{downside:.2f}% = {ev:.2f}%")
    if closing:
        try:
            days=(date.fromisoformat(str(closing)[:10])-(today or date.today())).days
            if days>0:
                ann=ev*365/days; out["annualized_ev_pct"]=round(ann,2)
                f+=f"; річна очікувана = {ev:.2f}%×365/{days} днів = {ann:.2f}%"
        except ValueError: pass
    if adv:
        liq=float(adv)*market; out["liquidity_usd_day"]=round(liq)
        f+=f"; ліквідність = середній обсяг×ціна = {float(adv):,.0f}×{market:g} = ${liq:,.0f}/день"
    out["formula"]=f; return out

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
    if not (SPREAD_MIN_PCT <= math["spread_pct"] <= SPREAD_MAX_PCT):
        return {"spread_pct": None, "annualized_pct": None,
                "implied_probability_pct": "нема даних",
                "spread_error": math["spread_pct"],
                "formula": (f"спред: помилка читання, пораховано "
                            f"{math['spread_pct']:.2f}% поза межами "
                            f"{SPREAD_MIN_PCT:g}%..{SPREAD_MAX_PCT:g}%, "
                            f"не публікується")}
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
    parse_hits = _parse_hits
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

def enrich(candidate, price_fn=None, volume_fn=None, text_fn=None,
           today=None, history_fn=None):
    """Forced flow only: locked shares for lock-up; merger spread from
    8-K deal price. Days of volume never from all shares outstanding."""
    from core.financials import _price
    from core.event_calendar import _history_points
    price_fn = price_fn or _price
    volume_fn = volume_fn or (lambda t: _history_points(t)[1])
    text_fn = text_fn or fetch_filing_text
    price, ccy = price_fn(candidate["ticker"])
    adv = volume_fn(candidate["ticker"])
    text = text_fn(candidate) or ""
    out = {**candidate, "price": price, "currency": ccy,
           "avg_daily_volume": adv, "holder_type": holder_type(text),
           "forced_shares": None, "deal_price": None,
           "spread_pct": None, "annualized_pct": None,
           "implied_probability_pct": "нема даних",
           "event_date": candidate.get("filed", "")}
    formulas = []
    if candidate["event"] == "lock-up":
        locked = parse_locked_shares(text)
        out["forced_shares"] = locked
        out["event_date"] = lockup_expiry(candidate.get("filed", ""))
        formulas.append(
            f"закінчення lock-up = дата проспекту IPO + 180 днів = "
            f"{candidate.get('filed','')} + 180 = {out['event_date']}")
        metrics = overhang_metrics(locked, None, adv)
        out.update(metrics)
        formulas.append(metrics["formula"].replace(
            "акцій у потоці", "заблокованих акцій"))
    elif candidate["event"] == "поглинання":
        deal = parse_deal_price(text)
        out["deal_price"] = deal
        closing = parse_closing(text)
        out["closing"] = closing
        out["conditions"] = parse_conditions(text)
        out["financing"] = parse_financing(text)
        unaffected = None
        try:
            if history_fn:
                unaffected = history_fn(candidate["ticker"], candidate.get("filed",""))
            else:
                pts,_ = _history_points(candidate["ticker"])
                filed_d = date.fromisoformat(str(candidate.get("filed",""))[:10])
                before = [c for d,c in pts if d < filed_d]
                unaffected = before[-1] if before else None
        except Exception:
            unaffected = None
        out["unaffected_price"] = unaffected
        metrics = spread_metrics(deal, price, unaffected, closing=closing,
                                 today=today) if deal else None
        if deal and price:
            dm = decision_metrics(deal, price, unaffected, closing, today, adv)
            out.update({k: dm[k] for k in ("downside_pct","expected_value_pct","annualized_ev_pct","liquidity_usd_day")})
            formulas.append(dm["formula"])
            formulas.append(f"дата закриття: {closing or 'нема даних'}; умови: {out['conditions']}; фінансування: {out['financing']}; ціна до оголошення: {unaffected if unaffected else 'нема даних'}")
        if metrics:
            out.update({k: metrics[k] for k in
                        ("spread_pct", "annualized_pct",
                         "implied_probability_pct")})
            if metrics.get("spread_error") is not None:
                out["spread_error"] = metrics["spread_error"]
                out["deal_price"] = None
            formulas.append(metrics["formula"])
            if not closing and metrics.get("spread_error") is None:
                formulas.append("річна дохідність: нема даних, "
                                "дата закриття у файлі не знайдена")
        else:
            formulas.append("спред: нема даних, ціна угоди у 8-K "
                            "не знайдена")
        out["days_of_volume"] = "нема даних"
        out["pct_of_float"] = "нема даних"
        formulas.append("дні обсягу: нема даних, вимушений потік "
                        "поглинання не дорівнює всім акціям в обігу")
    else:
        out["days_of_volume"] = "нема даних"
        out["pct_of_float"] = "нема даних"
        formulas.append("дні обсягу: нема даних, кількість акцій "
                        "розподілу у файлі не знайдена")
    out["formula"] = "; ".join(formulas)
    return out

_EVENT_FAMILY = {"lock-up": "lock_up", "поглинання": "merger",
                 "спін-оф": "spin_off"}

def _journal_values(c, today=None):
    from core.advanced_events import journal_row
    enriched = {**c,
                "family": c.get("family") or _EVENT_FAMILY.get(c.get("event", ""), ""),
                "discovery_price": c.get("discovery_price", c.get("price")),
                "source_level": c.get("source_level") or "1 — першоджерело SEC EDGAR",
                "event_date": c.get("closing") or c.get("event_date") or c.get("filed", ""),
                "date_certainty": c.get("date_certainty") or (
                    "точна дата закриття з файла" if c.get("closing")
                    else "дата події з файла; закриття — нема даних")}
    return journal_row(enriched, today=today)

def build_row(c, today=None):
    day = (today or date.today()).isoformat()
    # Advanced candidates may have no ticker/company yet (clinical
    # sponsor unmapped, UK snippet lead): empty stays empty, never
    # guessed, and must not crash the journal write.
    return [day, c.get("event", ""), c.get("company", ""),
            c.get("ticker", ""), c.get("event_date") or c.get("filed", ""),
            c.get("forced_shares") or "нема даних",
            "нема даних",  # float unknown from snippet; never guessed
            round(c["days_of_volume"], 2)
            if isinstance(c.get("days_of_volume"), float) else "нема даних",
            c.get("holder_type", "нема даних"),
            c.get("spread_pct") if c.get("spread_pct") is not None else "нема даних",
            c.get("annualized_pct") if c.get("annualized_pct") is not None else "нема даних",
            c.get("implied_probability_pct", "нема даних"),
            c.get("formula", ""), c.get("source", ""),
            "кандидат неперевірений, читати сам файл",
            c.get("closing") or "нема даних", c.get("conditions","нема даних"),
            c.get("financing","нема даних"),
            c.get("unaffected_price") or "нема даних",
            c.get("liquidity_usd_day","нема даних"),
            c.get("downside_pct","нема даних"),
            c.get("expected_value_pct","нема даних"),
            c.get("annualized_ev_pct","нема даних")] + _journal_values(c, today)

def _row_identity(values_row):
    """Dedupe identity from a written row: ticker, event, event
    date, company, source. Ticker+event+date alone collides for
    tickerless advanced candidates (clinical NCT source URL and
    UK snippet source keep them distinct)."""
    row = list(values_row) + [""] * 14
    return (row[3], row[1], row[4], row[2], row[13])


def _candidate_identity(c):
    return (c.get("ticker", ""), c.get("event", ""),
            c.get("event_date") or c.get("filed", ""),
            c.get("company", ""), c.get("source", ""))


def _ensure_tab_and_columns(sheet_id, token, http):
    """Create «Події — монітор» if absent and widen its grid to the
    full HEADER width BEFORE any A1:AN read/write: writing column
    AN into a 23/26-column grid is rejected by Sheets."""
    meta = http("GET", f"https://sheets.googleapis.com/v4/spreadsheets/"
                       f"{sheet_id}?fields=sheets.properties"
                       f"(sheetId,title,gridProperties)", token)
    props = None
    for sheet in meta.get("sheets", []):
        if sheet.get("properties", {}).get("title") == TAB:
            props = sheet["properties"]
            break
    if props is None:
        http("POST", f"https://sheets.googleapis.com/v4/spreadsheets/"
                     f"{sheet_id}:batchUpdate", token,
             {"requests": [{"addSheet": {"properties": {
                 "title": TAB,
                 "gridProperties": {"columnCount": len(HEADER)}}}}]})
        rng = quote(f"{TAB}!A1:{_LAST_COL}1", safe="")
        http("PUT", f"https://sheets.googleapis.com/v4/spreadsheets/"
                    f"{sheet_id}/values/{rng}?valueInputOption=USER_ENTERED",
             token, {"values": [HEADER]})
        return
    grid = props.get("gridProperties") or {}
    columns = grid.get("columnCount")
    if props.get("sheetId") is not None and columns is not None \
            and int(columns) < len(HEADER):
        http("POST", f"https://sheets.googleapis.com/v4/spreadsheets/"
                     f"{sheet_id}:batchUpdate", token,
             {"requests": [{"appendDimension": {
                 "sheetId": props["sheetId"], "dimension": "COLUMNS",
                 "length": len(HEADER) - int(columns)}}]})


def record_candidates(candidates, today=None, sheet_api=None, http=None):
    """Append candidates, then REREAD and count only verified rows.

    23 Dec lesson: agent claimed 6 recorded, only 1 confirmed. Return
    (verified_new_count, error); unconfirmed rows are named in error,
    never counted. Dedupe identity is ticker+event+event_date+
    company+source, matching what build_row writes.
    """
    if sheet_api is None or http is None:
        from core.special_situations import _sheet_api, _http
        sheet_api, http = sheet_api or _sheet_api, http or _http
    sheet_id, token, err = sheet_api()
    if err:
        return 0, err
    _ensure_tab_and_columns(sheet_id, token, http)
    rng = quote(f"{TAB}!A1:{_LAST_COL}500", safe="")
    values_url = (f"https://sheets.googleapis.com/v4/spreadsheets/"
                  f"{sheet_id}/values/{rng}")
    values = http("GET", values_url, token).get("values", [])
    if not values or list(values[0]) != HEADER:
        # Existing tab from before the journal columns: widen the
        # header row only; data rows are never rewritten here.
        rng = quote(f"{TAB}!A1:{_LAST_COL}1", safe="")
        http("PUT", f"https://sheets.googleapis.com/v4/spreadsheets/"
                    f"{sheet_id}/values/{rng}?valueInputOption=USER_ENTERED",
             token, {"values": [HEADER]})
        values = http("GET", values_url, token).get("values", [])
    existing = {_row_identity(v) for v in values[1:] if len(v) > 4}
    fresh = [c for c in candidates
             if _candidate_identity(c) not in existing]
    if not fresh:
        return 0, ""
    rows = [build_row(c, today) for c in fresh]
    http("POST", f"{values_url}:append"
                 f"?valueInputOption=RAW&insertDataOption=INSERT_ROWS",
         token, {"values": rows})
    after = http("GET", values_url, token).get("values", [])
    present = {_row_identity(v) for v in after[1:] if len(v) > 4}
    verified = [c for c in fresh if _candidate_identity(c) in present]
    missing = [c.get("ticker") or c.get("company") or c.get("event", "?")
               for c in fresh if c not in verified]
    err = ("запис не підтверджено перечитуванням: " + ", ".join(missing)
           if missing else "")
    return len(verified), err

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
        if (isinstance(e.get("days_of_volume"), float)
                and flow_gate(e["days_of_volume"])) or \
                e.get("spread_pct") is not None:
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
             f"кандидатів {len(enriched)}, записано і підтверджено "
             f"перечитуванням у «{TAB}» {written}"
             + (f", запис не вдався: {err}" if err else "") + "."]
    for c in enriched:
        days = c.get("days_of_volume")
        days_txt = f"{days:.2f}" if isinstance(days, float) else "нема даних"
        spread_txt = (f", спред {c['spread_pct']:.2f}%"
                      if c.get("spread_pct") is not None else "")
        dec = (f", закриття {c.get('closing') or 'нема даних'}, умови: {c.get('conditions','нема даних')}, "
               f"фінансування: {c.get('financing','нема даних')}, ціна до оголошення: {c.get('unaffected_price') or 'нема даних'}, "
               f"ліквідність ${c.get('liquidity_usd_day','нема даних')}/день, очікувана вартість {c.get('expected_value_pct','нема даних')}%"
               if c['event']=="поглинання" else "")
        lines.append(f"• {c['event']}: {c['company']} ({c['ticker']}), "
                     f"{c['form']} {c.get('filed','')}, дата події "
                     f"{c.get('event_date') or c.get('filed','')}, "
                     f"дні обсягу: {days_txt}{spread_txt}{dec}. "
                     f"Формула: {c.get('formula','')}")
    lines.append("Кандидати неперевірені, читати сам файл. Вердикту купувати нема.")
    return "\n".join(lines)
