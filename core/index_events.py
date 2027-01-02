"""Index-inclusion monitoring: public announcements only.

Best practice (Ruslana, 22 Dec 2026): funds must buy additions and sell
deletions by a known effective date. We record only PUBLIC announced
changes (never nonpublic info), remind BEFORE the effective date, and
afterwards append price before/after to «Події — результат» so the
strategy is scored honestly. No buy verdict.

Calendars: Russell reconstitution June; Nasdaq-100 December;
MSCI reviews Feb/May/Aug/Nov; S&P 500 changes any time.
Weekly check (Monday nightly): Tavily search per index, LLM extracts
structured JSON from snippets only, deduped in corememory.
"""
from __future__ import annotations
import json, logging, re
from datetime import date, timedelta
logger = logging.getLogger(__name__)
_NS, _KEY, _CHECK_KEY = "index_events", "announced", "last_weekly_check"
INDEXES = [
    ("Russell", "Russell 1000 2000 annual reconstitution additions deletions announced effective date"),
    ("Nasdaq-100", "Nasdaq-100 reconstitution additions removals announced effective date"),
    ("S&P 500", "S&P 500 index changes addition deletion announced effective date"),
    ("MSCI", "MSCI index review additions deletions announced effective date"),
]
REVIEW_MONTHS = {"Russell": {6}, "Nasdaq-100": {12},
                 "MSCI": {2, 5, 8, 11}, "S&P 500": set(range(1, 13))}

# FlowRatio >= 2.0 is OUR hypothesis to test in the journal (Deep
# Research 27 Dec 2026 found no literature threshold: fund flow is
# not precisely public). Never presented as a proven rule.
FLOW_RATIO_HYPOTHESIS = 2.0

def flow_ratio(forced_flow_usd, avg_daily_turnover_usd):
    """Forced passive flow / average daily turnover, formula shown.

    Both inputs must come from a named source / live history; a
    missing input stays «нема даних», the ratio is never guessed
    from index weight alone.
    """
    try:
        flow, adv = float(forced_flow_usd), float(avg_daily_turnover_usd)
    except (TypeError, ValueError):
        return {"flow_ratio": "нема даних",
                "formula": "FlowRatio: нема даних, нема оцінки вимушеного потоку або середнього денного обороту з джерела"}
    if flow <= 0 or adv <= 0:
        return {"flow_ratio": "нема даних",
                "formula": "FlowRatio: нема даних, потік або оборот не додатні"}
    ratio = flow / adv
    return {"flow_ratio": round(ratio, 2),
            "passes_hypothesis": ratio >= FLOW_RATIO_HYPOTHESIS,
            "formula": (f"FlowRatio = вимушений потік / середній денний оборот = "
                        f"${flow:,.0f} / ${adv:,.0f} = {ratio:.2f} "
                        f"(поріг ≥ {FLOW_RATIO_HYPOTHESIS:g} — наша гіпотеза для журналу, не доведене правило)")}

def attach_flow_ratio(event, turnover_fn=None):
    """Fill flow_ratio fields on one stored event in place.

    Turnover = price_before x 20-day avg volume from live history
    unless turnover_fn(ticker) supplies USD/day directly.
    """
    flow = event.get("forced_flow_usd")
    adv_usd = None
    try:
        if turnover_fn is not None:
            adv_usd = turnover_fn(event.get("ticker", ""))
        elif event.get("price_before"):
            from core.event_calendar import _history_points
            _pts, avg_vol = _history_points(event["ticker"])
            if avg_vol:
                adv_usd = float(event["price_before"]) * float(avg_vol)
    except Exception:
        logger.exception("flow ratio turnover failed %s", event.get("ticker"))
        adv_usd = None
    event.update(flow_ratio(flow, adv_usd))
    event["avg_daily_turnover_usd"] = round(adv_usd) if adv_usd else "нема даних"
    return event

def _load(key, default):
    try:
        from core.db import get_core_memory
        for row in get_core_memory(_NS):
            if row.get("key") == key:
                return json.loads(row["value"])
    except Exception:
        logger.exception("index events state unreadable")
    return default

def _save(key, value):
    try:
        from core.db import update_core_memory
        update_core_memory(_NS, key, json.dumps(value, ensure_ascii=False),
                           source="index_events", confidence=1.0)
    except Exception:
        logger.exception("index events state write failed")

def stored_events():
    """Announced index changes as calendar events (future effective)."""
    out = []
    for e in _load(_KEY, []):
        action = "входить в індекс" if e.get("action") == "addition" else "виходить з індексу"
        impact = ("вимушений попит фондів до дати включення; після дати попит зникає"
                  if e.get("action") == "addition" else
                  "вимушений продаж фондів до дати виключення; після дати тиск зникає")
        if e.get("forced_buying"):
            impact += f"; оцінка потоків з джерела: {e['forced_buying']}"
        out.append({"date": e["effective_date"], "company": e["company"],
                    "ticker": e["ticker"],
                    "event": f"{e['index']}: {action} (оголошено {e.get('announcement_date','?')})",
                    "impact": impact, "source": e.get("source", ""),
                    "price_before": e.get("price_before"),
                    "forced_flow_usd": e.get("forced_flow_usd"),
                    "flow_ratio": e.get("flow_ratio", "нема даних"),
                    "flow_ratio_formula": e.get("formula", ""),
                    "holder_type": "пасивні фонди"})
    return out

def parse_extracted(text):
    m = re.search(r"\[.*\]", text or "", re.S)
    if not m:
        return []
    try:
        rows = json.loads(m.group(0))
    except json.JSONDecodeError:
        return []
    out = []
    for r in rows if isinstance(rows, list) else []:
        try:
            eff = date.fromisoformat(str(r["effective_date"])[:10])
            ann = date.fromisoformat(str(r["announcement_date"])[:10])
        except (KeyError, ValueError):
            continue
        if r.get("action") not in ("addition", "deletion") or not r.get("ticker"):
            continue
        # Deep Research 27 Dec 2026: direct additions worked (+4.33% median
        # 2011-21), migrations did not (-1.66%). Kind only from source text.
        kind = str(r.get("kind", "unknown")).lower()
        if kind not in ("direct", "migration", "unknown"):
            kind = "unknown"
        out.append({"index": str(r.get("index", "")), "company": str(r.get("company", "")),
                    "ticker": str(r["ticker"]).upper(), "action": r["action"],
                    "announcement_date": ann.isoformat(),
                    "effective_date": eff.isoformat(),
                    "forced_buying": str(r.get("forced_buying", "")),
                    "forced_flow_usd": (float(r["forced_flow_usd"])
                                        if isinstance(r.get("forced_flow_usd"), (int, float))
                                        and r["forced_flow_usd"] > 0 else None),
                    "kind": kind,
                    "source": str(r.get("source", ""))})
    return out

def merge_new(existing, new, today):
    seen = {(e["index"], e["ticker"], e["effective_date"]) for e in existing}
    added = []
    for e in new:
        key = (e["index"], e["ticker"], e["effective_date"])
        # Only future effective dates help Ruslana act before the event.
        if key not in seen and date.fromisoformat(e["effective_date"]) >= today:
            existing.append(e); seen.add(key); added.append(e)
    # Prune long-past events, keep recent for result recording.
    existing = [e for e in existing
                if date.fromisoformat(e["effective_date"]) >= today - timedelta(days=7)]
    return existing, added

def weekly_check(today=None, search=None, llm=None, force=False):
    """Monday: search public announcements, extract, store. Returns text.

    force=True is the one-off test run Ruslana approved 22 Dec 2026:
    same check tonight, Monday schedule and its marker untouched.
    """
    today = today or date.today()
    if not force and today.weekday() != 0:
        return ""
    if not force and _load(_CHECK_KEY, "") == today.isoformat():
        return ""
    if search is None:
        from core.search import search_web as search
    blocks = []
    for name, query in INDEXES:
        # Search review indexes near their window; S&P 500 always.
        if today.month not in REVIEW_MONTHS[name] and \
           (today.month % 12) + 1 not in REVIEW_MONTHS[name]:
            continue
        try:
            result = search(f"{query} {today.year}", max_results=4)
        except Exception:
            logger.exception("index search failed %s", name)
            result = None
        if result:
            blocks.append(f"### {name}\n{result}")
    if not force:
        _save(_CHECK_KEY, today.isoformat())
    logger.info("index check run force=%s date=%s blocks=%s", force, today, len(blocks))
    if not blocks:
        return ""
    if llm is None:
        from core.llm import route_llm as llm
    prompt = (
        f"Сьогодні {today.isoformat()}. З результатів пошуку витягни ТІЛЬКИ "
        "публічно оголошені зміни індексів з майбутньою датою набуття чинності. "
        "Нічого не вигадуй; якщо дати або тікера нема в тексті — пропускай. "
        "Відповідь ТІЛЬКИ JSON-масив об'єктів: index, company, ticker, "
        "action (addition/deletion), kind (direct якщо компанія входить "
        "ззовні системи індексів, migration якщо переходить між індексами "
        "однієї родини, наприклад S&P 400 у S&P 500 або Russell 2000 у "
        "1000, unknown якщо з тексту не видно; не гадай), "
        "announcement_date (YYYY-MM-DD), "
        "effective_date (YYYY-MM-DD), forced_buying (оцінка потоків ТІЛЬКИ "
        "якщо є в джерелі, інакше \"\"), forced_flow_usd (та сама оцінка числом у доларах ТІЛЬКИ якщо в джерелі є сума, інакше null; не рахуй сам), source (URL). Порожній масив, якщо нема.\n\n"
        + "\n\n".join(blocks))
    try:
        answer, _provider = llm(
            [{"role": "system", "content": "Витягуєш факти тільки з наданого тексту."},
             {"role": "user", "content": prompt}], task_type="general")
    except Exception:
        logger.exception("index extraction failed")
        return ""
    existing, added = merge_new(_load(_KEY, []), parse_extracted(answer), today)
    # Capture price at discovery = honest 'before' for later scoring.
    for e in added:
        try:
            from core.financials import _price
            price, _ccy = _price(e["ticker"])
            e["price_before"] = float(price) if price else None
        except Exception:
            e["price_before"] = None
        attach_flow_ratio(e)
    _save(_KEY, existing)
    if not added:
        return ""
    lines = ["📅 Нові оголошені зміни індексів (публічні джерела):"]
    for e in added:
        kind_ua = {"direct": "пряме включення", "migration": "міграція, ігноруємо за дослідженням 27.12.2026",
                   "unknown": "тип невідомий з джерела"}.get(e.get("kind", "unknown"), "тип невідомий")
        note = ""
        if e["action"] == "addition" and e.get("kind") == "direct":
            fr = e.get("flow_ratio")
            note = (f" FlowRatio = {fr} ({e.get('formula','')}). "
                    "Кандидат події тільки якщо FlowRatio ≥ 2,0 (гіпотеза), вхід у день оголошення."
                    if isinstance(fr, (int, float)) else
                    " FlowRatio: нема даних (нема оцінки потоку з джерела). "
                    "Кандидат події тільки якщо FlowRatio ≥ 2,0 (гіпотеза), вхід у день оголошення.")
        if e["action"] == "deletion":
            note = " Після дати чинності перевірити через звичайні цінні ворота, не автоматична купівля."
        lines.append(f"• {e['index']}: {e['company']} ({e['ticker']}) "
                     f"{'входить' if e['action']=='addition' else 'виходить'} ({kind_ua}), "
                     f"оголошено {e['announcement_date']}, чинність "
                     f"{e['effective_date']}.{note} Джерело: {e['source']}")
    lines.append("Нагадаю за 2 і 1 день до дати. Це календар потоків, не рекомендація купувати.")
    return "\n".join(lines)
