"""Advanced event-driven discovery: calendar first, company second.

Ruslana approved 2 Jan 2027 (Moderna lesson): find future DATED
events before the announcement-day jump, across families — mergers,
possible offers, index flows, spin-offs, lock-ups, regulatory and
clinical binaries, activist campaigns, asset sales, litigation.
This module extends, never replaces, the existing four-type monitor
(core.event_monitor: lock-up/merger/spin-off + core.index_events).

Rules carried over unchanged: figures only from primary sources with
link and date; unknown stays «нема даних», never guessed; no buy
verdict ever; an event gives a date and a mechanism, it never
overrides the gates. Probability is a RANGE from three methods
(base rate / market-implied / conditions checklist), never one
invented percentage. Thresholds already in the system (FlowRatio
>= 2.0, bear loss <= 2% of portfolio) are labelled hypotheses the
journal will test, not literature facts.
"""
from __future__ import annotations
import json, logging, re
from datetime import date, timedelta
logger = logging.getLogger(__name__)

NO_DATA = "нема даних"
# Journal columns appended to «Події — монітор» after the existing
# monitor fields. One row per event incl. rejected, fixed at
# discovery so hindsight cannot rewrite the forecast.
JOURNAL_FIELDS = [
    "Дата виявлення", "Ціна виявлення", "Рівень джерела",
    "Родина події", "Дата події (вікно)", "Точність дати",
    "Якорі виплати (успіх/частковий/зрив)",
    "Ймовірність: діапазон і методи A/B/C",
    "Очікувана вартість: формула", "Втрата у ведмежому сценарії %",
    "Фальсифікація (що вбиває тезу)", "Рішення (paper/real/no)",
    "Ранг розміру", "Перегляд T-30/T-7/T-1/подія/+30",
    "Результат події", "Чистий результат % після податку/FX",
    "Помилка калібрування (p−результат)²",
]
FAMILIES = {
    "merger": "поглинання (підписана угода)",
    "possible_offer": "можлива пропозиція (possible offer)",
    "index": "індексний потік",
    "lock_up": "lock-up / нова пропозиція акцій",
    "spin_off": "спін-оф",
    "asset_sale": "продаж активу / повернення капіталу",
    "regulatory": "регуляторна бінарна подія (FDA/ліцензія/антимонопольне)",
    "clinical": "клінічний результат (фаза 2/3)",
    "activist": "активіст / управління",
    "distress": "борг / реструктуризація",
    "litigation": "суд / патент",
    "dilution": "розмивання (ATM/S-3/424B5) — стоп-фактор",
    "ownership": "сигнал власників (не каталізатор сам по собі)",
}
# What kills the thesis, per family; written BEFORE entry.
FALSIFICATION = {
    "merger": "умова не виконана (фінансування/голосування/HSR), outside date минула, угоду розірвано",
    "possible_offer": "покупець відмовився (walk away) або дедлайн Rule 2.6 минув без firm offer",
    "index": "це міграція, а не пряме включення; оцінка потоку хибна; FlowRatio < 2,0 (гіпотеза)",
    "lock_up": "eligible сплутано з проданим; фактичного продажу у Form 4/144 нема",
    "spin_off": "Form 10 показує слабкий баланс відокремленої компанії; дати зсунуто",
    "asset_sale": "продаж скасовано; ціну знижено; готівку не повертають власникам",
    "regulatory": "complete response / відмова; дату PDUFA зсунуто; обмежене схвалення",
    "clinical": "первинну кінцеву точку не досягнуто; readout зсунуто; партнер вийшов",
    "activist": "13D без конкретного плану (Item 4 — boilerplate); кампанію згорнуто",
    "distress": "going concern; ковенант порушено; розмивання рятує кредиторів, не акціонерів",
    "litigation": "рішення проти компанії; injunction; патент визнано недійсним",
    "dilution": "ATM/S-3 активне: нові акції тиснуть ціну до події",
    "ownership": "сигнал без дати і механізму — не теза",
}


def review_dates(event_date):
    """T-30/T-7/T-1/event/+30 review points; '' if date unknown."""
    try:
        when = date.fromisoformat(str(event_date)[:10])
    except (TypeError, ValueError):
        return NO_DATA
    pts = [(when + timedelta(days=d)).isoformat()
           for d in (-30, -7, -1, 0, 30)]
    return " / ".join(pts)


def expected_value(scenarios, costs_pct=0.0):
    """EV from scenario list [(label, probability, return_pct)].

    Probabilities must sum to ~1; a set that does not is returned as
    an explicit error, never silently normalised — invented
    precision is worse than «нема даних».
    """
    try:
        rows = [(str(l), float(p), float(r)) for l, p, r in scenarios]
    except (TypeError, ValueError):
        return {"ev_pct": NO_DATA, "formula": "очікувана вартість: нема даних, сценарії неповні"}
    total_p = sum(p for _l, p, _r in rows)
    if not rows or abs(total_p - 1.0) > 0.01:
        return {"ev_pct": NO_DATA,
                "formula": (f"очікувана вартість: нема даних, сума ймовірностей "
                            f"{total_p:.3f} ≠ 1 — сценарії треба перерахувати")}
    ev = sum(p * r for _l, p, r in rows) - float(costs_pct or 0.0)
    terms = " + ".join(f"{p:.3f}×{r:.2f}% ({l})" for l, p, r in rows)
    formula = f"очікувана вартість = {terms}"
    if costs_pct:
        formula += f" − витрати {float(costs_pct):.2f}% (спред/комісії/податок/FX)"
    formula += f" = {ev:.2f}%"
    return {"ev_pct": round(ev, 2), "formula": formula}


def implied_probability(price, deal_price, break_price):
    """Market-implied completion probability, labelled as pricing."""
    try:
        price, deal, brk = float(price), float(deal_price), float(break_price)
    except (TypeError, ValueError):
        return {"p_pct": NO_DATA, "formula": "ймовірність з ціни ринку: нема даних"}
    if not deal > brk:
        return {"p_pct": NO_DATA,
                "formula": "ймовірність з ціни ринку: нема даних, ціна угоди не вище ціни зриву"}
    p = (price - brk) / (deal - brk) * 100
    return {"p_pct": round(p, 1),
            "formula": (f"ймовірність, закладена ринком = (ціна − ціна зриву) / "
                        f"(ціна угоди − ціна зриву) × 100 = ({price:g} − {brk:g}) / "
                        f"({deal:g} − {brk:g}) × 100 = {p:.1f}% "
                        f"(це ціна ринку, не наш прогноз)")}


def calibration_error(p, outcome):
    """(p - outcome)^2 for a binary event; outcome 1 or 0."""
    try:
        p, outcome = float(p), float(outcome)
    except (TypeError, ValueError):
        return NO_DATA
    if outcome not in (0.0, 1.0) or not 0.0 <= p <= 1.0:
        return NO_DATA
    return round((p - outcome) ** 2, 4)


def journal_row(c, today=None):
    """Journal field values for one candidate dict, in JOURNAL_FIELDS
    order. Missing inputs stay «нема даних»; decision defaults to
    «no» — discovery is not admission to paper or real capital."""
    today = today or date.today()
    family = c.get("family") or ""
    ev = c.get("ev_formula") or NO_DATA
    return [
        c.get("discovery_date") or today.isoformat(),
        c.get("discovery_price") if c.get("discovery_price") is not None else NO_DATA,
        c.get("source_level") or NO_DATA,
        FAMILIES.get(family, family or NO_DATA),
        c.get("event_window") or c.get("event_date") or NO_DATA,
        c.get("date_certainty") or NO_DATA,
        c.get("payoff_anchors") or NO_DATA,
        c.get("probability_range") or NO_DATA,
        ev,
        c.get("bear_loss_pct") if c.get("bear_loss_pct") is not None else NO_DATA,
        c.get("falsification") or FALSIFICATION.get(family, NO_DATA),
        c.get("decision") or "no",
        c.get("size_rank") or NO_DATA,
        review_dates(c.get("event_date")),
        c.get("outcome") or "",
        c.get("net_return_pct") if c.get("net_return_pct") is not None else "",
        c.get("calibration_error") if c.get("calibration_error") is not None else "",
    ]


# --- EDGAR form monitor (extends event_monitor.QUERIES) -------------
# Narrow exact phrases only, same discipline as the four-type
# monitor. 8-K item numbers are not filterable in EFTS full-text, so
# the phrase carries the item's meaning; the filing itself is read
# before any conclusion.
EDGAR_FORM_QUERIES = [
    ("tender", "SC TO-T", '"tender offer" "per share in cash"'),
    ("tender-issuer", "SC TO-I", '"issuer tender offer" "per share"'),
    ("merger-stock", "S-4", '"Agreement and Plan of Merger" "exchange ratio"'),
    ("activist", "SC 13D", '"Item 4" "purpose of transaction"'),
    ("strategic-review", "8-K", '"strategic alternatives" "board of directors"'),
    ("asset-sale", "8-K", '"asset purchase agreement" "purchase price"'),
    ("special-dividend", "8-K", '"special cash dividend" "per share"'),
    ("liquidation", "8-K", '"plan of liquidation" "dissolution"'),
    ("going-concern", "10-K", '"substantial doubt" "going concern"'),
    ("dilution", "424B5", '"at-the-market" "offering" "shares"'),
    ("control-change", "8-K", '"change in control" "completed"'),
]
_FORM_FAMILY = {
    "tender": "merger", "tender-issuer": "asset_sale",
    "merger-stock": "merger", "activist": "activist",
    "strategic-review": "possible_offer", "asset-sale": "asset_sale",
    "special-dividend": "asset_sale", "liquidation": "asset_sale",
    "going-concern": "distress", "dilution": "dilution",
    "control-change": "ownership",
}


def scan_edgar_forms(days=7, today=None, fetch=None, limit=20):
    """EDGAR form scan reusing the existing monitor's hit parsing.

    Candidates unverified; family + falsification attached so the
    journal row is complete at discovery.
    """
    from core.event_monitor import _parse_hits, _fetch
    end = today or date.today()
    start = end - timedelta(days=max(1, int(days)))
    fetch = fetch or _fetch
    out, seen, failures = [], set(), 0
    for kind, form, phrase in EDGAR_FORM_QUERIES:
        try:
            hits = _parse_hits(fetch(form, phrase, start, end), kind)
        except Exception:
            logger.exception("edgar form scan failed %s", form)
            failures += 1
            continue
        for h in hits:
            key = (h["cik"], h["filed"], kind)
            if key in seen or not h["ticker"]:
                continue
            seen.add(key)
            family = _FORM_FAMILY.get(kind, "")
            out.append({**h, "form": form, "family": family,
                        "event": FAMILIES.get(family, kind),
                        "event_date": h.get("filed", ""),
                        "date_certainty": "дата подання точна; дата події — з самого файла",
                        "source_level": "1 — першоджерело SEC EDGAR",
                        "source": f"SEC EDGAR {form}, подано {h['filed']}, CIK {h['cik']}"})
            if len(out) >= limit:
                logger.warning("edgar form scan truncated at limit=%s; "
                               "more candidates may exist", limit)
                return out
    if failures == len(EDGAR_FORM_QUERIES):
        # Total failure must not look like "no candidates" (2 Jan audit).
        raise RuntimeError("edgar form scan: all queries failed")
    return out


# --- Clinical / regulatory calendar ---------------------------------
CT_API = "https://clinicaltrials.gov/api/v2/studies"


def clinical_query_url(phase="PHASE3", page_size=50):
    """ClinicalTrials.gov API v2 query: industry phase 2/3 studies
    with a future primary-completion date. Readout itself is a
    window, never an exact date — certainty says so."""
    from urllib.parse import urlencode
    params = {
        "query.cond": "",
        "filter.advanced": (
            f"AREA[Phase]{phase} AND AREA[LeadSponsorClass]INDUSTRY "
            "AND AREA[OverallStatus](RECRUITING OR ACTIVE_NOT_RECRUITING)"),
        "fields": ("NCTId,BriefTitle,LeadSponsorName,Phase,"
                   "PrimaryCompletionDate,PrimaryCompletionDateType,"
                   "OverallStatus,Condition"),
        "pageSize": str(page_size), "format": "json",
    }
    return CT_API + "?" + urlencode(params)


def parse_clinical_studies(payload, today=None, horizon_days=365):
    """Studies whose primary completion falls inside the horizon.

    Sponsor name only — ticker mapping is NOT guessed here; an
    unmapped sponsor stays a name until verified against SEC.
    """
    today = today or date.today()
    out = []
    for study in (payload or {}).get("studies", []):
        proto = study.get("protocolSection", {})
        ident = proto.get("identificationModule", {})
        sponsor = (proto.get("sponsorCollaboratorsModule", {})
                   .get("leadSponsor", {}).get("name", ""))
        status = proto.get("statusModule", {})
        pcd = status.get("primaryCompletionDateStruct", {})
        raw = str(pcd.get("date", ""))[:10]
        try:
            when = date.fromisoformat(raw if len(raw) == 10 else raw + "-01")
        except ValueError:
            continue
        if not today <= when <= today + timedelta(days=horizon_days):
            continue
        phases = proto.get("designModule", {}).get("phases", [])
        out.append({
            "company": sponsor, "ticker": "",
            "nct": ident.get("nctId", ""),
            "title": ident.get("briefTitle", ""),
            "phase": "/".join(phases),
            "family": "clinical", "event": FAMILIES["clinical"],
            "event_date": when.isoformat(),
            "event_window": raw,
            "date_certainty": ("оцінка ClinicalTrials.gov "
                               f"({pcd.get('type', 'ESTIMATED')}); "
                               "readout — вікно, не точна дата"),
            "source_level": "1 — першоджерело ClinicalTrials.gov",
            "source": f"https://clinicaltrials.gov/study/{ident.get('nctId','')}",
        })
    return out


def fetch_clinical(today=None, http_get=None, phases=("PHASE3", "PHASE2")):
    """Live ClinicalTrials.gov fetch, deduped by NCT id.

    Phase 2 and phase 3 queries overlap (a PHASE2/PHASE3 study is in
    both), so the same NCT id must appear once; first occurrence
    (phase 3 query) wins. Raises if every phase query fails, so a
    dead source never looks like "no studies".
    """
    if http_get is None:
        import requests
        http_get = lambda url: requests.get(url, timeout=30).json()  # noqa: E731
    out, seen, failures = [], set(), 0
    for phase in phases:
        try:
            studies = parse_clinical_studies(
                http_get(clinical_query_url(phase)), today=today)
        except Exception:
            logger.exception("clinical fetch failed %s", phase)
            failures += 1
            continue
        for study in studies:
            key = study.get("nct") or (study.get("company", ""),
                                        study.get("title", ""),
                                        study.get("event_date", ""))
            if key in seen:
                continue
            seen.add(key)
            out.append(study)
    if phases and failures == len(phases):
        raise RuntimeError("clinical fetch: all phase queries failed")
    return out


_MONTHS = {m: i + 1 for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july",
     "august", "september", "october", "november", "december"])}


def parse_pdufa(text):
    """PDUFA target action date from a company release; explicit
    phrase + full date only, quarters never guessed."""
    m = re.search(
        r"(?:PDUFA|target action date|prescription drug user fee act)"
        r"[^.]{0,160}?(January|February|March|April|May|June|July|"
        r"August|September|October|November|December) (\d{1,2}), (20\d\d)",
        text or "", re.I)
    if not m:
        return None
    return date(int(m.group(3)), _MONTHS[m.group(1).lower()],
                int(m.group(2))).isoformat()


# --- UK takeover monitor (Rule 2.6) ----------------------------------
def rule26_deadline(announcement_date, extension_days=0):
    """UK Takeover Code Rule 2.6: a named possible-offer bidder
    normally has 28 days to announce a firm offer or no intention
    to bid. Extensions are granted by the Panel and announced —
    extension_days only from that announcement, never assumed."""
    try:
        start = date.fromisoformat(str(announcement_date)[:10])
    except (TypeError, ValueError):
        return None
    return (start + timedelta(days=28 + int(extension_days or 0))).isoformat()


def parse_possible_offer(text, announcement_date=None):
    """Possible-offer facts from RNS/Panel text; explicit only.

    Returns None unless the text actually says possible offer /
    Rule 2.6 — a rumour headline is not a dated event.
    """
    t = text or ""
    low = t.lower()
    if "possible offer" not in low and "rule 2.6" not in low:
        return None
    deadline = None
    m = re.search(r"(?:deadline|by 5\.00 p\.m\. on|not later than)"
                  r"[^.]{0,120}?(\d{1,2}) (January|February|March|April|"
                  r"May|June|July|August|September|October|November|"
                  r"December) (20\d\d)", t, re.I)
    if m:
        deadline = date(int(m.group(3)), _MONTHS[m.group(2).lower()],
                        int(m.group(1))).isoformat()
    elif announcement_date:
        deadline = rule26_deadline(announcement_date)
    ext = re.search(r"extension[^.]{0,80}?(\d{1,2}) (January|February|"
                    r"March|April|May|June|July|August|September|"
                    r"October|November|December) (20\d\d)", t, re.I)
    if ext:
        deadline = date(int(ext.group(3)), _MONTHS[ext.group(2).lower()],
                        int(ext.group(1))).isoformat()
    return {"family": "possible_offer", "event": FAMILIES["possible_offer"],
            "event_date": deadline or "",
            "date_certainty": ("точна: дедлайн Rule 2.6 з оголошення"
                               if deadline else
                               "нема даних: дедлайн у тексті не знайдено"),
            "source_level": "1 — RNS / Takeover Panel, якщо текст звідти; "
                            "перевірити саме оголошення"}


def scan_uk_takeovers(search=None, today=None):
    """UK possible offers via web search snippets, parsed strictly.

    No free structured RNS feed is wired; snippets are leads only
    (source level named), the RNS announcement itself decides.
    """
    today = today or date.today()
    if search is None:
        from core.search import search_web as search
    query = ("UK possible offer Rule 2.6 deadline announcement "
             f"{today.year}")
    try:
        # Adapter: search_web accepts max_results today, but a search
        # callable without it must not die silently into "zero offers".
        import inspect
        params = inspect.signature(search).parameters
        if "max_results" in params or any(
                p.kind == inspect.Parameter.VAR_KEYWORD
                for p in params.values()):
            result = search(query, max_results=6)
        else:
            result = search(query)
    except Exception:
        logger.exception("uk takeover search failed")
        raise
    if result is None:
        # search_web returns None when unavailable (no key / failure):
        # that is a failed source, not zero possible offers.
        raise RuntimeError("uk takeover search unavailable (None result)")
    out = []
    for block in re.split(r"\n{2,}", result or ""):
        parsed = parse_possible_offer(block)
        if parsed and parsed["event_date"]:
            try:
                if date.fromisoformat(parsed["event_date"]) < today:
                    continue
            except ValueError:
                continue
            out.append({**parsed, "company": "", "ticker": "",
                        "source": block.strip()[:300],
                        "source_level": "3 — пошуковий сніпет, читати RNS"})
    return out


# --- Weekly advanced scan (Monday, inside nightly) -------------------
_NS, _KEY = "advanced_events", "last_weekly_scan"


def _state():
    """Per-source scan state dict; {} when absent/unreadable.

    Legacy state was a bare date string meaning "scanned that day";
    it is read as complete for that date so upgrading does not
    rescan a Monday already done.
    """
    try:
        from core.db import get_core_memory
        for row in get_core_memory(_NS):
            if row.get("key") == _KEY:
                value = row["value"]
                if isinstance(value, str) and value.startswith("{"):
                    return json.loads(value)
                if value:
                    return {"date": str(value), "sources": {},
                            "record": "ok", "legacy": True}
    except Exception:
        logger.exception("advanced events state unreadable")
    return {}


def _save(state):
    try:
        from core.db import update_core_memory
        update_core_memory(_NS, _KEY, json.dumps(state),
                           source="advanced_events", confidence=1.0)
    except Exception:
        logger.exception("advanced events state write failed")


def _scan_complete(state, today):
    """True only when every source and the journal write succeeded
    today; a failed source leaves the day retryable."""
    if state.get("date") != today.isoformat():
        return False
    if state.get("legacy"):
        return True
    sources = state.get("sources") or {}
    return (all(sources.get(name) == "ok"
                for name in ("edgar", "clinical", "uk"))
            and state.get("record") in ("ok", "none"))


def weekly_advanced_scan(today=None, force=False, edgar=None,
                         clinical=None, uk=None, record=None):
    """Monday: EDGAR forms + clinical calendar + UK possible offers.

    Candidates are recorded in the «Події — монітор» journal via the
    existing monitor's verified write (record_candidates, deduped,
    read back) — chat text alone would lose them. Each source's
    success/failure is kept in state; only a fully successful day
    suppresses a retry, so a total source failure never marks the
    day scanned. No buy verdict.
    """
    today = today or date.today()
    if not force and today.weekday() != 0:
        return ""
    if not force and _scan_complete(_state(), today):
        return ""
    sections, status, candidates = [], {}, []

    def run_source(name, fn):
        try:
            result = fn(today=today)
        except Exception:
            logger.exception("advanced %s scan failed", name)
            status[name] = "failed"
            return []
        status[name] = "ok"
        return result or []

    forms = run_source("edgar", edgar or scan_edgar_forms)
    candidates.extend(forms)
    if forms:
        lines = [f"📅 Розширений монітор подій (EDGAR форми): кандидатів {len(forms)}."]
        for c in forms:
            lines.append(
                f"• {c['event']}: {c['company']} ({c['ticker']}), "
                f"{c['form']} {c.get('filed','')}. Фальсифікація: "
                f"{FALSIFICATION.get(c.get('family',''), NO_DATA)}. "
                f"Джерело: {c['source']}")
        sections.append("\n".join(lines))
    studies = run_source("clinical", clinical or fetch_clinical)
    candidates.extend(studies)
    if studies:
        lines = [f"🧬 Клінічний календар (фаза 2/3, primary completion "
                 f"у межах року): {len(studies)} досліджень. "
                 f"Тікер спонсора не вгадується — звіряти з SEC."]
        for s in studies[:15]:
            lines.append(
                f"• {s['company']}, {s['phase']}, {s['nct']}, "
                f"primary completion {s['event_window']} "
                f"({s['date_certainty']}). {s['source']}")
        sections.append("\n".join(lines))
    offers = run_source("uk", uk or scan_uk_takeovers)
    candidates.extend(offers)
    if offers:
        lines = [f"🇬🇧 UK possible offers (Rule 2.6): {len(offers)}."]
        for o in offers:
            lines.append(f"• дедлайн {o['event_date']} ({o['date_certainty']}). "
                         f"Лід із пошуку, читати RNS: {o['source']}")
        sections.append("\n".join(lines))

    failed = [name for name, st in status.items() if st != "ok"]
    if failed:
        sections.append("⚠️ Джерела не відповіли: " + ", ".join(failed)
                        + ". Це не «кандидатів нема» — скан можна "
                          "повторити сьогодні.")
    record_status = "none"
    if candidates:
        if record is None:
            from core.event_monitor import record_candidates as record
        try:
            written, err = record(candidates, today=today)
        except Exception as exc:
            written, err = 0, str(exc)[:150]
        record_status = "failed" if err else "ok"
        sections.append(
            f"Журнал «Події — монітор»: кандидатів {len(candidates)}, "
            f"записано і підтверджено перечитуванням {written}"
            + (f", запис не вдався: {err}" if err else "") + ".")
    _save({"date": today.isoformat(), "sources": status,
           "record": record_status})
    if not sections:
        return ""
    sections.append("Кандидати неперевірені, читати першоджерело. "
                    "Вердикту купувати нема; подія не скасовує ворота.")
    return "\n\n".join(sections)
