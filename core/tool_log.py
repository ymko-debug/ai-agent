"""Tool log: a visible record of what the agent actually did.

Every chat-tool call (web_search, company_financials, check_prices,
record_screening_result, add_correction) is written to core memory under
namespace 'tool_log': time, tool, short args, short result. That namespace
is not injected into the prompt (semantic retrieval reads user/agent/task
only), so the log never pollutes the model's context. It survives redeploys
because it lives in the database, like the corrections journal.

Usage in chat (web or Telegram):
  журнал інструментів   -> last 15 tool calls, newest last

Why: on 15 Dec 2026 the NCAV test failed because web search returned
irrelevant results, and nobody could see what queries the agent had sent.
With this log, Ruslana (or Olive) can read exactly what was asked and what
came back, instead of guessing.
"""
from __future__ import annotations
import logging
import re
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

NAMESPACE = "tool_log"
KEEP = 50            # prune older entries on write
ARGS_MAX = 200       # chars of args kept
RESULT_MAX = 300     # chars of result kept

LIST_RE = re.compile(r"^\s*журнал інструментів\s*[.!]?\s*$", re.IGNORECASE)

# Args that are safe and useful to show. Anything else is dropped, so a
# future tool argument can never leak a secret into the log by accident.
_SAFE_ARG_KEYS = ("query", "symbol", "company", "ticker", "rule", "verdict")


def _short(text: str, limit: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def log_tool(name: str, args: dict, result: str) -> None:
    """Record one tool call. Never raises: logging must not break the tool."""
    try:
        from core.db import update_core_memory, get_core_memory, delete_core_memory
        safe = {k: _short(args.get(k, ""), 120)
                for k in _SAFE_ARG_KEYS if args and args.get(k)}
        stamp = datetime.now(timezone.utc)
        key = stamp.strftime("%Y%m%d%H%M%S%f")
        value = (f"{stamp.strftime('%d.%m %H:%M')} UTC · {name}"
                 + (f" · {safe}" if safe else "")
                 + f" → {_short(result, RESULT_MAX)}")
        update_core_memory(NAMESPACE, key, _short(value, ARGS_MAX + RESULT_MAX + 60),
                           source="tool_log", confidence=1.0)
        rows = get_core_memory(NAMESPACE)
        for row in rows[:-KEEP] if len(rows) > KEEP else []:
            delete_core_memory(NAMESPACE, row["key"])
    except Exception:
        logger.exception("tool log write failed for %s", name)


def handle_tool_log_command(prompt: str):
    """Return answer dict if prompt asks for the tool log, else None."""
    if not LIST_RE.match(prompt or ""):
        return None
    from core.db import get_core_memory
    rows = get_core_memory(NAMESPACE)
    if not rows:
        text = ("Журнал інструментів порожній. Він почне заповнюватися, "
                "коли я викликатиму пошук, фінанси чи ціни.")
    else:
        lines = [f"{i}. {r['value']}" for i, r in enumerate(rows[-15:], 1)]
        text = "Останні виклики інструментів:\n" + "\n".join(lines)
    return {"answer": text, "provider": "Tool log",
            "search_label": "🧾 журнал інструментів"}
