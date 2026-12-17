"""Nightly background work, run by GitHub Actions cron hitting /nightly.

Deep/slow models are fine here: nobody waits. Tasks:
1. Price marks: alert only on NEW crossings below buy price.
2. Memory review: deep model proposes cleanup (never deletes itself).
3. Day summary: corrections + open threads, short.
Result goes to Ruslana in Telegram. Silent price section if no crossings.
"""
from __future__ import annotations
import logging, os
from datetime import datetime, timedelta, timezone
logger = logging.getLogger(__name__)

# Two GitHub crons fire nightly (00:17 Vienna + 01:17 backup in case the
# first is skipped). The backup must not repeat a completed run: skip if
# the last completion is younger than this window. A manual daytime run
# still works. If the marker cannot be read, run anyway — a duplicate
# report is better than silence.
SKIP_WINDOW = timedelta(hours=3)
_MARKER_NAMESPACE = "nightly"
_MARKER_KEY = "last_completed"

def _recently_completed(now: datetime | None = None) -> bool:
    try:
        from core.db import get_core_memory
        rows = get_core_memory(_MARKER_NAMESPACE)
        for row in rows:
            if row.get("key") == _MARKER_KEY:
                done = datetime.fromisoformat(row["value"])
                if done.tzinfo is None:
                    done = done.replace(tzinfo=timezone.utc)
                return (now or datetime.now(timezone.utc)) - done < SKIP_WINDOW
        return False
    except Exception:
        logger.exception("nightly completion marker unreadable; running anyway")
        return False

def _mark_completed(now: datetime | None = None) -> None:
    try:
        from core.db import update_core_memory
        update_core_memory(_MARKER_NAMESPACE, _MARKER_KEY,
                           (now or datetime.now(timezone.utc)).isoformat(),
                           source="nightly", confidence=1.0)
    except Exception:
        logger.exception("nightly completion marker write failed")

def _price_section() -> str:
    from core.prices import check_all, load_watchlist, save_watchlist
    rows = check_all()
    new = [r for r in rows if r.get("below_buy") and not r.get("alerted_below")]
    entries = load_watchlist()
    by_symbol = {r["symbol"]: r for r in rows}
    for e in entries:
        r = by_symbol.get(e["symbol"])
        if r:
            e["alerted_below"] = bool(r.get("below_buy"))
    save_watchlist(entries)
    if not new:
        return ""
    lines = [f"• {r['name']} ({r['symbol']}): {r['last_price']} {r.get('currency','')}, "
             f"межа {r['buy_price']}" for r in new]
    return "🔔 Нові нижче межі купівлі:\n" + "\n".join(lines)

def _memory_section() -> str:
    try:
        from core.db import get_core_memory
        rows = get_core_memory()
        if not rows:
            return ""
        rows = [r for r in rows if r["namespace"] in ("user","agent","corrections")]
        facts = "\n".join(f"- [{r['namespace']}] {r['value']}" for r in rows[:200])
        from core.llm import route_llm
        answer, _ = route_llm([
            {"role": "system", "content":
             "Ти переглядаєш пам'ять агента вночі. Знайди дублі, суперечності "
             "і застаріле. Нічого не видаляй сам — тільки запропонуй список "
             "коротко, українською. Якщо все чисто, так і скажи одним рядком."},
            {"role": "user", "content": facts},
        ], task_type="synthesis")
        return "🧠 Перегляд пам'яті:\n" + answer.strip()
    except Exception:
        logger.exception("nightly memory review failed")
        return "🧠 Перегляд пам'яті не вдався цієї ночі."

def _corrections_section() -> str:
    try:
        from core.db import get_core_memory
        rows = get_core_memory("corrections")
        if not rows:
            return ""
        return "📝 Правила з журналу поправок: " + str(len(rows))
    except Exception:
        return ""

def _improvement_section() -> str:
    """Agent proposes its own improvements; Ruslana approves, Olive builds."""
    try:
        from core.db import get_core_memory
        rows = get_core_memory()
        rows = [r for r in rows if r["namespace"] in ("user","agent","corrections")]
        facts = "\n".join(f"- [{r['namespace']}] {r['value']}" for r in rows[:150])
        from core.llm import route_llm
        answer, _ = route_llm([
            {"role": "system", "content":
             "Ти агент Руслани. Подивися на свою пам'ять і поправки. "
             "Запропонуй щонайбільше 3 конкретні вдосконалення себе: "
             "якого інструмента чи даних тобі бракує, що працює погано. "
             "Коротко, українською, списком. Якщо все добре, скажи одним рядком."},
            {"role": "user", "content": facts or "Пам'ять порожня."},
        ], task_type="synthesis")
        return "🔧 Що мені треба вдосконалити:\n" + answer.strip()
    except Exception:
        logger.exception("nightly improvement section failed")
        return ""



def _netnet_section() -> str:
    """Night net-net search: screener candidates, verify live, record new."""
    try:
        from core.runner import run_conversation
        answer, _provider = run_conversation([
            {"role": "system", "content":
             "Ти агент Руслани, нічна робота. Виконай net-net пошук: "
             "1) screen_companies min_ratio=1.0; "
             "2) read_screening_sheet, відкинь тих, хто вже є у вкладці; "
             "3) по кожному новому (макс 10) company_financials, перерахуй ціна/NCAV за живою ціною; "
             "4) запиши record_screening_result тільки тих, у кого ціна/NCAV <= 1, вердикт тільки спостерігати, з джерелом і датою ціни; "
             "5) звітуй коротко українською: перевірив стільки, нових записав стільки, імена. "
             "Якщо нових нема, так і скажи одним рядком."},
            {"role": "user", "content": "Нічний net-net пошук."},
        ], channel="nightly")
        return "🔎 Net-net пошук:\n" + answer.strip()
    except Exception:
        logger.exception("nightly netnet failed")
        return "🔎 Net-net пошук цієї ночі не вдався."

def run_nightly() -> dict:
    if _recently_completed():
        logger.info("nightly already completed within %s; backup run skipped",
                    SKIP_WINDOW)
        return {"sent": False, "skipped": True,
                "text": "Нічна робота вже виконана; запасний запуск пропущено."}
    sections = [s for s in (_price_section(), _memory_section(),
                            _corrections_section(), _netnet_section(), _improvement_section()) if s]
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
    # Mark only when the report actually went out (or no chat is configured):
    # if sending failed, the backup run an hour later should retry.
    if sent or not chat_id:
        _mark_completed()
    return {"sent": sent, "skipped": False, "text": text}
