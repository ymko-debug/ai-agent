"""Special-situations monitor: merger / spin-off / liquidation events.

Discovery: narrow SEC EDGAR full-text search over recent 8-K filings
(exact deal phrases only), then a small-cap gate in code (market cap
= live price x shares outstanding from SEC, cap $2bn; unknown cap
excluded, never guessed). Candidates unverified: deal price, closing
date and risk come from the filing, checked before recording.
Recording appends one row to «Особливі ситуації» tab of main sheet
(created with header if missing), spread and annualized return as
formulas in words and numbers:
  spread % = (deal price - market price) / market price x 100
  annualized % = spread % / years to closing
No buy verdict ever. Weekly spread check re-reads the tab, refreshes
price/spread/annualized/check date in place; nightly Mondays only.
Spread guard (29 Dec 2026, SPWH 983% from a stale price): market
price is always fetched live at record time and stamped today, a
passed-in price is never trusted; a spread outside -20%..+50% is a
data/reading error, never recorded or published.
"""
from __future__ import annotations
import logging, os, re
from datetime import date, timedelta
from urllib.parse import quote
import requests
logger = logging.getLogger(__name__)
TAB = "Особливі ситуації"
HEADER = ["Дата запису","Компанія","Тікер","Тип події","Ціна угоди",
          "Ціна ринку","Дата ціни","Спред %","Формула словами і цифрами",
          "Очікуване закриття","Річна дохідність %","Ризик",
          "Джерело","Дата перевірки"]
HEADERS = {"User-Agent": "personal-research-agent contact@example.com"}
EFTS = "https://efts.sec.gov/LATEST/search-index"
MAX_MARKET_CAP = 2_000_000_000
# Single source for both monitors: outside = data/reading error.
SPREAD_MIN_PCT, SPREAD_MAX_PCT = -20.0, 50.0
PHRASES = [
    ("поглинання", '"Agreement and Plan of Merger" "per share in cash"'),
    ("спін-оф", '"spin-off" "distribution date"'),
    ("ліквідація", '"plan of liquidation" "dissolution"'),
]

def classify(text: str):
    t = (text or "").lower()
    if "plan of liquidation" in t or "liquidating distribution" in t:
        return "ліквідація"
    if "spin-off" in t or "spin off" in t or "separation and distribution" in t:
        return "спін-оф"
    if "agreement and plan of merger" in t or "tender offer" in t:
        return "поглинання"
    return None

def spread_math(deal_price, market_price, closing=None, today=None):
    try:
        deal, mkt = float(deal_price), float(market_price)
    except (TypeError, ValueError):
        return None
    if deal <= 0 or mkt <= 0:
        return None
    spread = (deal - mkt) / mkt * 100
    formula = (f"Спред = (ціна угоди − ціна ринку) / ціна ринку × 100 = "
               f"({deal:g} − {mkt:g}) / {mkt:g} × 100 = {spread:.1f}%")
    annualized = years = None
    if closing:
        try:
            close_d = date.fromisoformat(str(closing)[:10])
        except ValueError:
            close_d = None
        if close_d:
            days = (close_d - (today or date.today())).days
            if days > 0:
                years = days / 365
                annualized = spread / years
                formula += (f"; річна дохідність = спред / строк у роках = "
                            f"{spread:.1f}% / {years:.2f} = {annualized:.1f}%")
    return {"spread_pct": round(spread, 2),
            "annualized_pct": round(annualized, 2) if annualized is not None else None,
            "years": round(years, 3) if years else None, "formula": formula}

def spread_guard(math):
    """'' if spread is publishable, else explicit data-error text."""
    if math is None:
        return ""
    if SPREAD_MIN_PCT <= math["spread_pct"] <= SPREAD_MAX_PCT:
        return ""
    return (f"спред аномальний: пораховано {math['spread_pct']:.1f}% "
            f"поза межами {SPREAD_MIN_PCT:g}%..{SPREAD_MAX_PCT:g}% — "
            f"помилка даних (застаріла ціна або не та ціна угоди), "
            f"не публікую")

def resolve_market_price(args, today=None, price_fn=None):
    """Live market price + today's date; passed-in price never used.

    Returns (args_with_live_price, '') or (None, error). No live USD
    price -> no record: a stale price is how SPWH got a 983% spread.
    """
    if price_fn is None:
        from core.financials import _price as price_fn
    ticker = str(args.get("ticker", "")).strip()
    price, ccy = price_fn(ticker)
    if not price or ccy != "USD":
        return None, (f"живу ціну {ticker} у USD не отримав "
                      f"(валюта: {ccy or 'нема даних'}) — не записую "
                      f"за переданою/застарілою ціною")
    out = dict(args)
    out["market_price"] = float(price)
    out["price_date"] = (today or date.today()).isoformat()
    return out, ""

def small_cap(price, shares, cap=MAX_MARKET_CAP):
    try:
        return bool(price) and bool(shares) and float(price) * float(shares) <= cap
    except (TypeError, ValueError):
        return False

def parse_hits(payload, event_type):
    out, seen = [], set()
    for hit in (payload or {}).get("hits", {}).get("hits", []):
        src = hit.get("_source", {})
        names, ciks = src.get("display_names") or [], src.get("ciks") or []
        if not names or not ciks or ciks[0] in seen:
            continue
        seen.add(ciks[0])
        m = re.search(r"\(([A-Z][A-Z0-9.\-]{0,9})\)\s*\(CIK", names[0])
        out.append({"company": re.sub(r"\s*\(.*$", "", names[0]).strip(),
                    "ticker": m.group(1) if m else "",
                    "cik": str(ciks[0]).lstrip("0"), "event": event_type,
                    "filed": src.get("file_date", ""),
                    "form": src.get("form", "8-K")})
    return out

def _shares_outstanding(cik):
    url = (f"https://data.sec.gov/api/xbrl/companyconcept/CIK"
           f"{int(cik):010d}/dei/EntityCommonStockSharesOutstanding.json")
    try:
        r = requests.get(url, headers=HEADERS, timeout=20)
        if r.status_code != 200:
            return None
        rows = [x for x in r.json().get("units", {}).get("shares", [])
                if x.get("val")]
        return max(rows, key=lambda x: x.get("end", ""))["val"] if rows else None
    except Exception:
        return None

def screen_special_situations(days=7, limit=15, today=None) -> str:
    from core.financials import _price
    end = today or date.today()
    start = end - timedelta(days=max(1, int(days)))
    found = []
    try:
        for event, phrase in PHRASES:
            r = requests.get(EFTS, headers=HEADERS, timeout=30, params={
                "q": phrase, "dateRange": "custom",
                "startdt": start.isoformat(), "enddt": end.isoformat(),
                "forms": "8-K"})
            if r.status_code == 200:
                found += parse_hits(r.json(), event)
    except Exception as e:
        return f"Монітор особливих ситуацій не спрацював: {e}"
    kept, checked = [], 0
    for c in found:
        if len(kept) >= limit or checked >= 40:
            break
        if not c["ticker"]:
            continue
        checked += 1
        price, ccy = _price(c["ticker"])
        shares = _shares_outstanding(c["cik"])
        if ccy != "USD" or not small_cap(price, shares):
            continue
        kept.append({**c, "price": price,
                     "market_cap_m": round(price * shares / 1e6)})
    lines = [f"Особливі ситуації (SEC 8-K, {start}–{end}): подій знайдено "
             f"{len(found)}, малих компаній (капіталізація до $2 млрд) "
             f"після воріт: {len(kept)}."]
    for c in kept:
        lines.append(f"{c['company']} ({c['ticker']}): {c['event']}, "
                     f"8-K подано {c['filed']}, ціна {c['price']} USD, "
                     f"капіталізація ~${c['market_cap_m']} млн")
    lines.append("Кандидати неперевірені: ціну угоди, строк закриття і ризик "
                 "бери тільки з самого 8-K, потім record_special_situation. "
                 "Вердикту купувати монітор не дає.")
    return "\n".join(lines)

def _sheet_api():
    from core.sheet_thresholds import _credentials_info, DEFAULT_SHEET_ID
    info = _credentials_info()
    if info is None:
        return None, None, "немає GOOGLE_SERVICE_ACCOUNT_JSON"
    sheet_id = os.environ.get("BUFFETT_SHEET_ID", DEFAULT_SHEET_ID)
    from google.auth.transport.requests import Request
    from google.oauth2 import service_account
    creds = service_account.Credentials.from_service_account_info(
        info, scopes=["https://www.googleapis.com/auth/spreadsheets"])
    creds.refresh(Request())
    return sheet_id, creds.token, ""

def _http(method, url, token, payload=None):
    import httpx
    proxy = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
    verify = os.environ.get("SSL_CERT_FILE") or True
    with httpx.Client(trust_env=False, proxy=proxy, verify=verify,
                      timeout=25) as c:
        resp = c.request(method, url,
                         headers={"Authorization": f"Bearer {token}"},
                         json=payload)
    resp.raise_for_status()
    return resp.json()

def _ensure_tab(sheet_id, token):
    meta = _http("GET", f"https://sheets.googleapis.com/v4/spreadsheets/"
                        f"{sheet_id}?fields=sheets.properties.title", token)
    if TAB in [s["properties"]["title"] for s in meta.get("sheets", [])]:
        return
    _http("POST", f"https://sheets.googleapis.com/v4/spreadsheets/"
                  f"{sheet_id}:batchUpdate", token,
          {"requests": [{"addSheet": {"properties": {"title": TAB}}}]})
    rng = quote(f"{TAB}!A1:N1", safe="")
    _http("PUT", f"https://sheets.googleapis.com/v4/spreadsheets/{sheet_id}"
                 f"/values/{rng}?valueInputOption=USER_ENTERED", token,
          {"values": [HEADER]})

def build_row(args, today=None):
    math = spread_math(args.get("deal_price"), args.get("market_price"),
                       args.get("closing_date"), today=today)
    if math is None:
        return None, "нема ціни угоди або ціни ринку — спред не порахувати"
    guard = spread_guard(math)
    if guard:
        return None, guard + "; рядок не записую, перевір ціни"
    day = (today or date.today()).isoformat()
    # Numbers stay numbers: as text with USER_ENTERED, Sheets parsed
    # deal price 3.05 as the date-like "03.05" (21 Dec 2026, SPWH row).
    return [day, str(args.get("company", "")), str(args.get("ticker", "")),
            str(args.get("event_type", "")), float(args["deal_price"]),
            float(args["market_price"]), str(args.get("price_date", day)),
            round(math["spread_pct"], 1), math["formula"],
            str(args.get("closing_date", "") or "нема даних"),
            round(math["annualized_pct"], 1)
            if math["annualized_pct"] is not None else "нема даних",
            str(args.get("risk", "")), str(args.get("source", "")), day], ""

def record_special_situation(args) -> tuple[bool, str]:
    if not str(args.get("source", "")).strip():
        return False, "нема джерела (8-K) — не записую"
    if not str(args.get("company", "")).strip() or \
            not str(args.get("ticker", "")).strip():
        return False, "нема компанії або тікера — не записую"
    args, err = resolve_market_price(args)
    if err:
        return False, err
    row, err = build_row(args)
    if row is None:
        return False, err
    try:
        sheet_id, token, err = _sheet_api()
        if err:
            return False, err
        _ensure_tab(sheet_id, token)
        rng = quote(f"{TAB}!A1:N1", safe="")
        _http("POST", f"https://sheets.googleapis.com/v4/spreadsheets/"
                      f"{sheet_id}/values/{rng}:append"
                      f"?valueInputOption=RAW"
                      f"&insertDataOption=INSERT_ROWS", token,
              {"values": [row]})
        rng = quote(f"{TAB}!A1:N200", safe="")
        values = _http("GET", f"https://sheets.googleapis.com/v4/"
                              f"spreadsheets/{sheet_id}/values/{rng}",
                       token).get("values", [])
        if not any(len(v) > 2 and v[2] == row[2] and v[0] == row[0]
                   for v in values):
            return False, "запис не підтвердився перечитуванням вкладки"
    except Exception as e:
        logger.warning("special situation record failed: %s", e)
        return False, str(e)[:200]
    return True, (f"Записано у вкладку «{TAB}» і перевірено перечитуванням: "
                  f"{row[1]} ({row[2]}), спред {row[7]:.1f}%, "
                  f"річна дохідність {row[10]}. {row[8]}")

def weekly_due(today=None):
    return (today or date.today()).weekday() == 0

def check_special_spreads(today=None) -> str:
    from core.financials import _price
    day = today or date.today()
    try:
        sheet_id, token, err = _sheet_api()
        if err:
            return f"Перевірка спредів не вдалася: {err}"
        _ensure_tab(sheet_id, token)
        rng = quote(f"{TAB}!A1:N200", safe="")
        values = _http("GET", f"https://sheets.googleapis.com/v4/"
                              f"spreadsheets/{sheet_id}/values/{rng}",
                       token).get("values", [])
    except Exception as e:
        return f"Перевірка спредів не вдалася: {str(e)[:200]}"
    rows = values[1:] if values else []
    if not rows:
        return "Особливі ситуації: записаних угод нема, спред перевіряти нема що."
    lines, updates = [], []
    for i, v in enumerate(rows, start=2):
        v = list(v) + [""] * (14 - len(v))
        ticker, deal, closing = v[2], v[4], v[9]
        price, _ccy = _price(ticker) if ticker else (None, "")
        math = spread_math(deal, price,
                           closing if closing != "нема даних" else None,
                           today=day) if price else None
        if not math:
            lines.append(f"{v[1]} ({ticker}): ціну не отримав, рядок не чіпав")
            continue
        guard = spread_guard(math)
        if guard:
            lines.append(f"{v[1]} ({ticker}): ціна {price}, {guard}; "
                         f"рядок не чіпав")
            continue
        try:
            v[4] = float(str(deal).replace(",", "."))
        except ValueError:
            pass  # unparseable deal cell: leave as read, spread uses math
        v[5], v[6] = float(price), day.isoformat()
        v[7], v[8] = round(math["spread_pct"], 1), math["formula"]
        v[10] = (round(math["annualized_pct"], 1)
                 if math["annualized_pct"] is not None else "нема даних")
        v[13] = day.isoformat()
        updates.append({"range": f"{TAB}!A{i}:N{i}", "values": [v[:14]]})
        lines.append(f"{v[1]} ({ticker}): ціна {price}, спред "
                     f"{math['spread_pct']:.1f}%, річна дохідність "
                     f"{v[10]}%, закриття {closing}, ризик: {v[11]}")
    if updates:
        try:
            _http("POST", f"https://sheets.googleapis.com/v4/spreadsheets/"
                          f"{sheet_id}/values:batchUpdate", token,
                  {"valueInputOption": "RAW", "data": updates})
        except Exception as e:
            return ("Спред пораховано, але запис у вкладку не вдався: "
                    f"{str(e)[:150]}\n" + "\n".join(lines))
    return ("Особливі ситуації, тижнева перевірка спреду "
            f"({day.isoformat()}):\n" + "\n".join(lines) +
            "\nВердикту купувати монітор не дає, рішення Руслани.")
