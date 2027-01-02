"""Nightly background work, run by GitHub Actions cron hitting /nightly.

Deep/slow models are fine here: nobody waits. Tasks:
1. Price marks: alert only on NEW crossings below buy price since the
   last report. The already-reported set lives in corememory, not in
   watchlist.json: Render's disk is ephemeral, a fresh instance reset
   alerted_below to False and the same list went out every night.
2. Memory review: ONE line only — clean, or the problem named.
   Never a restatement of the rules.
3. Corrections count.
4. Net-net search.
No self-improvement proposals here: generated from memory they only
restated rules. Improvements live in /improve (core/background.py),
on Ruslana's press, with new-data and no-repeat gates.
Result goes to Ruslana in Telegram. Silent price section if no crossings.
"""
from __future__ import annotations
import logging, os
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo
logger = logging.getLogger(__name__)

# Two GitHub crons fire nightly (00:17 Vienna + 01:17 backup in case the
# first is skipped), but GitHub delays them by hours — on 18 Dec 2026 the
# runs landed 03:15 and 06:29 Vienna, over 3 hours apart, so a time window
# let both reports through. Guard by calendar date instead: one nightly
# report per Vienna date. The marker holds the Vienna date of the last
# completed run; if it is today, the backup is skipped however late it
# fires. No marker (first run failed or never sent) — the backup runs as
# before. If the marker cannot be read, run anyway — a duplicate report
# is better than silence.
_VIENNA = ZoneInfo("Europe/Vienna")
_MARKER_NAMESPACE = "nightly"
_MARKER_KEY = "last_completed"

def _vienna_date(now: datetime | None = None) -> date:
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(_VIENNA).date()

def _marker_date(value: str) -> date:
    # New markers are a plain Vienna date; older ones are a timestamp,
    # read in Vienna time so the transition night still guards correctly.
    try:
        return date.fromisoformat(value)
    except ValueError:
        done = datetime.fromisoformat(value)
        if done.tzinfo is None:
            done = done.replace(tzinfo=timezone.utc)
        return done.astimezone(_VIENNA).date()

def _already_completed_today(now: datetime | None = None) -> bool:
    try:
        from core.db import get_core_memory
        rows = get_core_memory(_MARKER_NAMESPACE)
        for row in rows:
            if row.get("key") == _MARKER_KEY:
                return _marker_date(row["value"]) == _vienna_date(now)
        return False
    except Exception:
        logger.exception("nightly completion marker unreadable; running anyway")
        return False

# Old name, kept so nothing importing it breaks.
_recently_completed = _already_completed_today

def _mark_completed(now: datetime | None = None) -> None:
    try:
        from core.db import update_core_memory
        update_core_memory(_MARKER_NAMESPACE, _MARKER_KEY,
                           _vienna_date(now).isoformat(),
                           source="nightly", confidence=1.0)
    except Exception:
        logger.exception("nightly completion marker write failed")

_ALERTED_KEY = "alerted_below"

def _alerted_symbols() -> set:
    """Symbols already reported below their buy limit (corememory)."""
    import json
    try:
        from core.db import get_core_memory
        for row in get_core_memory(_MARKER_NAMESPACE):
            if row.get("key") == _ALERTED_KEY:
                return set(json.loads(row["value"]))
    except Exception:
        logger.exception("nightly alerted-below state unreadable")
    return set()

def _save_alerted_symbols(symbols: set) -> None:
    import json
    try:
        from core.db import update_core_memory
        update_core_memory(_MARKER_NAMESPACE, _ALERTED_KEY,
                           json.dumps(sorted(symbols)),
                           source="nightly", confidence=1.0)
    except Exception:
        logger.exception("nightly alerted-below state write failed")

def _price_section() -> str:
    from core.prices import check_all
    rows = check_all()
    below = [r for r in rows if r.get("below_buy")]
    already = _alerted_symbols()
    new = [r for r in below if r["symbol"] not in already]
    # Current below set becomes the reported set: a name that climbs
    # back above its limit drops out and re-arms for the next crossing.
    _save_alerted_symbols({r["symbol"] for r in below})
    if not new:
        return "🔔 Нових нижче межі купівлі нема."
    lines = [f"• {r['name']} ({r['symbol']}): {r['last_price']} {r.get('currency','')}, "
             f"межа {r['buy_price']}" for r in new]
    return "🔔 Нові нижче межі купівлі:\n" + "\n".join(lines)

# Nightly memory-review prompt budget. 200 full rows made Kimi time
# out on 31 Dec 2026; the verdict is one line, so cap the prompt:
# each value clipped, total capped, rows sampled evenly across the
# whole memory (rows arrive ordered by namespace/key, so taking the
# first N would blind the review to later namespaces).
_MEMORY_VALUE_CHARS = 240
_MEMORY_PROMPT_CHARS = 12000

def _memory_facts(rows: list) -> str:
    lines = [f"- [{r['namespace']}] {str(r['value'])[:_MEMORY_VALUE_CHARS]}"
             for r in rows]
    total = sum(len(ln) + 1 for ln in lines)
    if total <= _MEMORY_PROMPT_CHARS:
        return "\n".join(lines)
    keep = max(1, int(len(lines) * _MEMORY_PROMPT_CHARS / total))
    step = len(lines) / keep
    sampled = [lines[int(i * step)] for i in range(keep)]
    return "\n".join(sampled)

def _memory_section() -> tuple[str, bool]:
    """(section text, synthesis_ok). synthesis_ok=False when the LLM
    synthesis failed (30 Dec 2026: "All providers failed" went out and
    the night was still marked completed, so the backup run skipped
    its retry). run_nightly must not mark completion then."""
    try:
        from core.db import get_core_memory
        rows = get_core_memory()
        if not rows:
            return "", True
        rows = [r for r in rows if r["namespace"] in ("user","agent","corrections")]
        if not rows:
            return "🧠 Пам'ять чиста.", True
        facts = _memory_facts(rows)
        from core.llm import route_llm
        answer, provider = route_llm([
            {"role": "system", "content":
             "Ти переглядаєш пам'ять агента вночі: дублі, суперечності, "
             "застаріле, сміття. Відповідь РІВНО одним рядком українською: "
             "або «Пам'ять чиста.», або «Проблема в пам'яті: <коротко що саме>». "
             "Не переказуй правила і факти з пам'яті, жодних списків."},
            {"role": "user", "content": facts},
        ], task_type="synthesis")
        if provider == "Error" or answer.startswith("All providers failed"):
            logger.error("nightly memory synthesis failed: %s", answer[:200])
            return "🧠 Перегляд пам'яті не вдався цієї ночі.", False
        # Code guard: whatever the model returns, one line goes out.
        line = next((ln.strip(" -*#") for ln in answer.splitlines()
                     if ln.strip()), "")
        if not line:
            return "🧠 Перегляд пам'яті не вдався цієї ночі.", False
        return "🧠 " + line[:200], True
    except Exception:
        logger.exception("nightly memory review failed")
        return "🧠 Перегляд пам'яті не вдався цієї ночі.", False

def _corrections_section() -> str:
    try:
        from core.db import get_core_memory
        rows = get_core_memory("corrections")
        if not rows:
            return ""
        return "📝 Правила з журналу поправок: " + str(len(rows))
    except Exception:
        return ""

def _netnet_section() -> str:
    """Night net-net search: screener candidates, verify live, record new."""
    try:
        from core.runner import run_conversation
        answer, _provider = run_conversation([
            {"role": "system", "content":
             "Ти агент Руслани, нічна робота. Виконай net-net пошук: "
             "1) screen_companies min_ratio=1.0 (Японія), screen_us_companies (США) і screen_taiwan_companies (Тайвань); "
             "2) read_screening_sheet, відкинь тих, хто вже є у вкладці; "
             "3) по кожному новому (макс 25) company_financials, перерахуй ціна/NCAV за живою ціною; "
             "4) запиши record_screening_result тільки тих, у кого ціна/NCAV <= 1, вердикт тільки спостерігати, з джерелом і датою ціни; "
             "5) звітуй коротко українською: перевірив стільки, нових записав стільки, імена. "
             "Якщо нових нема, так і скажи одним рядком."},
            {"role": "user", "content": "Нічний net-net пошук."},
        ], channel="nightly")
        return "🔎 Net-net пошук:\n" + answer.strip()
    except Exception:
        logger.exception("nightly netnet failed")
        return "🔎 Net-net пошук цієї ночі не вдався."

def _special_section() -> str:
    """Weekly (Monday) spread check for recorded special situations."""
    try:
        from core.special_situations import weekly_due, check_special_spreads
        if not weekly_due(_vienna_date()):
            return ""
        return "📐 " + check_special_spreads(today=_vienna_date())
    except Exception:
        logger.exception("nightly special situations failed")
        return "📐 Перевірка спредів особливих ситуацій цієї ночі не вдалася."

def _event_section() -> str:
    """Event calendar + four-type monitor weekly scan (Monday)."""
    parts = []
    try:
        from core.event_calendar import event_section
        parts.append(event_section(today=_vienna_date()))
    except Exception:
        logger.exception("nightly event calendar failed")
        parts.append("📅 Календар подій цієї ночі не спрацював.")
    try:
        from core.event_monitor import weekly_scan
        parts.append(weekly_scan(today=_vienna_date()))
    except Exception:
        logger.exception("nightly event monitor failed")
        parts.append("📅 Монітор подій цієї ночі не спрацював.")
    try:
        from core.advanced_events import weekly_advanced_scan
        parts.append(weekly_advanced_scan(today=_vienna_date()))
    except Exception:
        logger.exception("nightly advanced events failed")
        parts.append("📅 Розширений монітор подій цієї ночі не спрацював.")
    return "\n\n".join(x for x in parts if x)

def run_nightly() -> dict:
    if _already_completed_today():
        logger.info("nightly already completed today (Vienna date); "
                    "backup run skipped")
        return {"sent": False, "skipped": True,
                "text": "Нічна робота вже виконана; запасний запуск пропущено."}
    memory_text, synthesis_ok = _memory_section()
    sections = [s for s in (_event_section(), _price_section(), memory_text,
                            _corrections_section(), _netnet_section(), _special_section()) if s]
    if "All providers failed" in "\n".join(sections):
        synthesis_ok = False
    text = "\n\n".join(sections) if sections else "🌙 Нічна перевірка: усе спокійно."
    sent = False
    chat_id = os.getenv("TELEGRAM_ALLOWED_USER_IDS", "").split(",")[0].strip()
    if chat_id:
        try:
            from telegram_bot import send_message
            send_message(int(chat_id), text)
            sent = True
        except Exception:
            logger.exception("nightly telegram send failed")
    # Mark only when the report actually went out (or no chat is
    # configured) AND synthesis succeeded: if sending or the LLM
    # synthesis failed, the backup run later should retry instead of
    # skipping (30 Dec 2026 provider failure was marked completed).
    completed = bool((sent or not chat_id) and synthesis_ok)
    if completed:
        _mark_completed()
    elif not synthesis_ok:
        logger.warning("nightly synthesis failed; not marking completed, "
                       "backup run will retry")
    return {"sent": sent, "skipped": False, "text": text,
            "synthesis_ok": synthesis_ok, "completed": completed}
