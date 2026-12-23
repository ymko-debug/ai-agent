"""Event calendar: known-date flows (index inclusion, lock-up, deal closing).

Ruslana's rule (22 Dec 2026): a record after the event does not help;
she needs a message BEFORE the date — what happens, when, and the
potential price impact (forced demand appears or disappears). After
the event, expected vs actual is appended to the sheet so the strategy
can be scored honestly. No buy verdict ever.

Runs inside nightly (GitHub Actions wakes Render daily), so no extra
wake-ups. Reminders at 2 and 1 days before, deduped in corememory —
each event reminds at most twice, never daily spam.
"""
from __future__ import annotations
import json, logging
from datetime import date, timedelta
from urllib.parse import quote
logger = logging.getLogger(__name__)
TAB = "Події — результат"
HEADER = ["Дата події","Компанія","Тікер","Подія","Очікування",
          "Ціна до","Ціна після","Зміна %","Формула словами і цифрами",
          "Джерело","Дата запису","Акцій розблоковано","% від вільного обігу",
          "Дні обсягу торгів","Тип власників","Ціна -5 днів","Ціна +1 день",
          "Ціна +5 днів","Ціна +20 днів"]
# Seeded known dates. ANT lock-up tranches from final prospectus 424B4
# (18 Nov 2026), verified 22 Dec 2026. Special-situations closing dates
# are read live from the «Особливі ситуації» tab, not seeded here.
EVENTS = [
    {"date": "2027-01-05", "company": "Anthropic", "ticker": "ANT",
     "event": "Lock-up: до 303 млн акцій можуть продавати", "unlock_shares": 303_000_000, "holder_type": "ранні власники за проспектом",
     "impact": "пропозиція з'являється, вимушеного покупця нема — тиск вниз можливий",
     "source": "424B4 prospectus, release table"},
    {"date": "2027-01-19", "company": "Anthropic", "ticker": "ANT",
     "event": "Lock-up: до 353 млн акцій можуть продавати", "unlock_shares": 353_000_000, "holder_type": "ранні власники за проспектом",
     "impact": "пропозиція з'являється, вимушеного покупця нема — тиск вниз можливий",
     "source": "424B4 prospectus, release table"},
    {"date": "2027-02-02", "company": "Anthropic", "ticker": "ANT",
     "event": "Lock-up: до 353 млн акцій можуть продавати", "unlock_shares": 353_000_000, "holder_type": "ранні власники за проспектом",
     "impact": "пропозиція з'являється, вимушеного покупця нема — тиск вниз можливий",
     "source": "424B4 prospectus, release table"},
    {"date": "2027-05-17", "company": "Anthropic", "ticker": "ANT",
     "event": "Lock-up: до 3,0 млрд акцій (день 180 або після Q1 звіту, що раніше)", "unlock_shares": 3_000_000_000, "holder_type": "основні ранні власники",
     "impact": "найбільша пропозиція; дата може зсунутися раніше за Q1 звітом",
     "source": "424B4 prospectus, release table"},
    {"date": "2027-11-18", "company": "Anthropic", "ticker": "ANT",
     "event": "Lock-up: останній, засновники і великі власники (день 365 або після Q3)", "holder_type": "засновники і великі власники",
     "impact": "пропозиція з'являється; дата може зсунутися раніше за Q3 звітом",
     "source": "424B4 prospectus, release table"},
]
_NS, _SENT_KEY, _DONE_KEY = "event_calendar", "reminded", "recorded"

def _state(key):
    try:
        from core.db import get_core_memory
        for row in get_core_memory(_NS):
            if row.get("key") == key:
                return set(json.loads(row["value"]))
    except Exception:
        logger.exception("event calendar state unreadable")
    return set()

def _save(key, values):
    try:
        from core.db import update_core_memory
        update_core_memory(_NS, key, json.dumps(sorted(values)),
                           source="event_calendar", confidence=1.0)
    except Exception:
        logger.exception("event calendar state write failed")


def supply_metrics(unlock_shares, float_shares=None, avg_daily_volume=None):
    """Professional lock-up fields; missing inputs stay explicit."""
    pct = (unlock_shares / float_shares * 100
           if unlock_shares and float_shares else "нема даних")
    days = (unlock_shares / avg_daily_volume
            if unlock_shares and avg_daily_volume else "нема даних")
    return {"unlock_shares": unlock_shares or "нема даних",
            "pct_of_float": pct, "days_of_volume": days}

def price_offsets(points, event_date):
    """Closes at -5/+1/+5/+20 trading days around event; points sorted."""
    pts = sorted(points)
    idx = next((i for i,(d,_) in enumerate(pts) if d >= event_date), None)
    out = {}
    for label, off in [("minus5",-5),("plus1",1),("plus5",5),("plus20",20)]:
        j = None if idx is None else idx + off
        out[label] = pts[j][1] if j is not None and 0 <= j < len(pts) else "нема даних"
    return out

def _history_points(ticker):
    """Daily closes+volumes from Yahoo chart; ([],None) on failure."""
    try:
        import httpx
        from datetime import datetime, timezone
        r = httpx.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}",
                      params={"range":"6mo","interval":"1d"},
                      headers={"User-Agent":"Mozilla/5.0"}, timeout=15)
        res = r.json()["chart"]["result"][0]
        q = res["indicators"]["quote"][0]
        pts, vols = [], []
        for ts,c,v in zip(res["timestamp"], q["close"], q["volume"]):
            if c is not None:
                pts.append((datetime.fromtimestamp(ts, timezone.utc).date(), float(c)))
            if v:
                vols.append(float(v))
        avg = sum(vols[-20:])/len(vols[-20:]) if vols else None
        return sorted(pts), avg
    except Exception:
        logger.exception("event history fetch failed")
        return [], None

def special_events():
    """Closing dates from «Особливі ситуації» tab (live, not seeded)."""
    try:
        from core.special_situations import _sheet_api, _http, TAB as STAB
        sheet_id, token, err = _sheet_api()
        if err:
            return []
        rng = quote(f"{STAB}!A1:N200", safe="")
        values = _http("GET", f"https://sheets.googleapis.com/v4/"
                              f"spreadsheets/{sheet_id}/values/{rng}",
                       token).get("values", [])
        out = []
        for v in values[1:]:
            v = list(v) + [""] * (14 - len(v))
            try:
                closing = date.fromisoformat(str(v[9])[:10])
            except ValueError:
                continue
            out.append({"date": closing.isoformat(), "company": v[1],
                        "ticker": v[2],
                        "event": f"Закриття угоди ({v[3]}), ціна угоди {v[4]}",
                        "impact": "дата виходу відома; якщо угода зірветься, ціна падає назад",
                        "source": v[12] or "Особливі ситуації"})
        return out
    except Exception:
        logger.exception("special events read failed")
        return []

def _all_events():
    from core.index_events import stored_events
    return EVENTS + special_events() + stored_events()

def due_reminders(today=None, events=None, sent=None):
    today = today or date.today()
    sent = _state(_SENT_KEY) if sent is None else sent
    out = []
    for e in _all_events() if events is None else events:
        try:
            when = date.fromisoformat(e["date"])
        except (KeyError, ValueError):
            continue
        days = (when - today).days
        if days in (1, 2):
            key = f"{e['ticker']}|{e['date']}|{days}"
            if key not in sent:
                out.append({**e, "days_left": days, "key": key})
    return out

def reminder_text(reminders):
    lines = ["📅 Події з датою, нагадування перед подією:"]
    for e in reminders:
        lines.append(
            f"• {e['company']} ({e['ticker']}), {e['date']} "
            f"(через {e['days_left']} дн.): {e['event']}. "
            f"Потенційний вплив: {e['impact']}. "
            + (f"Розблоковано акцій: {e['unlock_shares']:,}; власники: "
               f"{e.get('holder_type','нема даних')}. " if e.get("unlock_shares") else "")
            + f"Джерело: {e['source']}.")
    lines.append("Це календар потоків, не рекомендація купувати. Рішення Руслани.")
    return "\n".join(lines)

def _record_result(e, today):
    """Append expected vs actual after the event; price fetched live."""
    from core.financials import _price
    from core.special_situations import _sheet_api, _http, _ensure_tab
    price, _ccy = _price(e["ticker"])
    sheet_id, token, err = _sheet_api()
    if err:
        return False
    # Reuse tab-ensure logic shape: create our tab if missing.
    meta = _http("GET", f"https://sheets.googleapis.com/v4/spreadsheets/"
                        f"{sheet_id}?fields=sheets.properties.title", token)
    if TAB not in [s["properties"]["title"] for s in meta.get("sheets", [])]:
        _http("POST", f"https://sheets.googleapis.com/v4/spreadsheets/"
                      f"{sheet_id}:batchUpdate", token,
              {"requests": [{"addSheet": {"properties": {"title": TAB}}}]})
        rng = quote(f"{TAB}!A1:S1", safe="")
        _http("PUT", f"https://sheets.googleapis.com/v4/spreadsheets/"
                     f"{sheet_id}/values/{rng}?valueInputOption=USER_ENTERED",
              token, {"values": [HEADER]})
    pts, avg_vol = _history_points(e["ticker"])
    metrics = supply_metrics(e.get("unlock_shares"), e.get("float_shares"), avg_vol)
    offsets = price_offsets(pts, date.fromisoformat(e["date"]))
    before = e.get("price_before") or (offsets["minus5"] if offsets["minus5"] != "нема даних" else None)
    change = ((float(price) - before) / before * 100
              if price and before else "нема даних")
    row = [e["date"], e["company"], e["ticker"], e["event"], e["impact"],
           before if before else "нема даних",
           float(price) if price else "нема даних", change,
           "зміна % = (ціна після − ціна до) / ціна до × 100"
           + (f" = ({price} − {before}) / {before} × 100" if price and before
              else "; ціну до не зафіксовано автоматично"),
           e["source"], today.isoformat(),
           metrics["unlock_shares"], metrics["pct_of_float"],
           metrics["days_of_volume"], e.get("holder_type", "нема даних"),
           offsets["minus5"], offsets["plus1"], offsets["plus5"],
           offsets["plus20"]]
    rng = quote(f"{TAB}!A1:S1", safe="")
    _http("POST", f"https://sheets.googleapis.com/v4/spreadsheets/"
                  f"{sheet_id}/values/{rng}:append"
                  f"?valueInputOption=RAW&insertDataOption=INSERT_ROWS",
          token, {"values": [row]})
    return True

def event_section(today=None):
    """Nightly hook: reminders before, result record after. '' if quiet."""
    today = today or date.today()
    parts = []
    try:
        from core.index_events import weekly_check
        weekly = weekly_check(today)
        if weekly:
            parts.append(weekly)
    except Exception:
        logger.exception("index weekly check failed")
    reminders = due_reminders(today)
    if reminders:
        parts.append(reminder_text(reminders))
        _save(_SENT_KEY, _state(_SENT_KEY) | {e["key"] for e in reminders})
    done = _state(_DONE_KEY)
    for e in _all_events():
        try:
            when = date.fromisoformat(e["date"])
        except (KeyError, ValueError):
            continue
        key = f"{e['ticker']}|{e['date']}"
        if when + timedelta(days=21) <= today <= when + timedelta(days=40) and key not in done:
            try:
                if _record_result(e, today):
                    done.add(key)
                    parts.append(f"📅 Подія минула, результат записано у "
                                 f"вкладку «{TAB}»: {e['company']} "
                                 f"({e['ticker']}), {e['date']}.")
            except Exception:
                logger.exception("event result record failed")
    _save(_DONE_KEY, done)
    return "\n\n".join(parts)
