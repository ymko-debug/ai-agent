"""Corrections journal: user corrections become standing rules.

Usage in chat (web or Telegram):
  поправка: <rule>     -> saved to core memory, namespace 'corrections'
  журнал поправок      -> list saved corrections
Corrections live in the database (corememory), so they survive redeploys
and are injected into the system prompt with the rest of core memory.
"""
from __future__ import annotations
import re
from datetime import datetime, timezone

ADD_RE = re.compile(r"^\s*поправка\s*[:\-]\s*(.+)$", re.IGNORECASE | re.DOTALL)
LIST_RE = re.compile(r"^\s*журнал поправок\s*[.!]?\s*$", re.IGNORECASE)

USAGE = ("Напиши: поправка: <правило>. Наприклад: "
         "«поправка: ціни завжди показуй з датою». "
         "Список: «журнал поправок».")


def handle_correction_command(prompt: str):
    """Return answer dict if prompt is a corrections command, else None."""
    if LIST_RE.match(prompt or ""):
        from core.db import get_core_memory
        rows = get_core_memory("corrections")
        if not rows:
            text = "Журнал поправок порожній. " + USAGE
        else:
            lines = [f"{i}. {r['value']}" for i, r in enumerate(rows, 1)]
            text = "Твої поправки-правила:\n" + "\n".join(lines)
        return {"answer": text, "provider": "Corrections",
                "search_label": "📝 поправки"}
    m = ADD_RE.match(prompt or "")
    if m:
        rule = m.group(1).strip()
        if not rule:
            return {"answer": USAGE, "provider": "Corrections",
                    "search_label": "📝 поправки"}
        from core.db import update_core_memory
        key = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S%f")
        update_core_memory("corrections", key, rule,
                           source="user_correction", confidence=1.0)
        return {"answer": f"Записав у журнал поправок: «{rule}». "
                          "Тепер це правило для мене.",
                "provider": "Corrections", "search_label": "📝 поправки"}
    return None
