"""core/session_continuity.py — one task at a time + context after sleep.

Two failures this closes (29 Dec 2026):
1. Two Telegram messages were processed in parallel and both wrote the
   same sheet row (row 32 overwrote the CFTC rule). Background tasks
   from separate webhook requests run concurrently, so a plain lock is
   not enough either: lock acquisition order is not FIFO. session_turn
   is a ticket queue per session — tasks run strictly in arrival order,
   one at a time. Re-entrant for the owning thread, so a handler that
   wraps save+process and the agent entry point inside it do not
   deadlock.
2. After Render sleep the agent said it did not see the previous
   session. History was only the last 6 messages and nothing named the
   recent tasks explicitly. build_continuity_block reads the last
   tasks from the database (Postgres survives sleep) and the prompt
   injects them every turn, next to the corrections journal and notes
   that build_system_prompt already injects. The model must use that
   block instead of claiming there was no previous session.
"""
from __future__ import annotations

import logging
import threading
from contextlib import contextmanager
from typing import Iterator, List, Dict

logger = logging.getLogger(__name__)


class _SessionQueue:
    """FIFO ticket queue for one session, re-entrant for the owner."""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._next_ticket = 0
        self._serving = 0
        self._owner: int | None = None
        self._depth = 0

    @contextmanager
    def turn(self) -> Iterator[None]:
        me = threading.get_ident()
        with self._cond:
            if self._owner == me:
                self._depth += 1
                ticket = None
            else:
                ticket = self._next_ticket
                self._next_ticket += 1
                while ticket != self._serving or self._owner is not None:
                    self._cond.wait()
                self._owner = me
                self._depth = 1
        try:
            yield
        finally:
            with self._cond:
                self._depth -= 1
                if self._depth == 0:
                    self._owner = None
                    if ticket is not None:
                        self._serving += 1
                    self._cond.notify_all()


_queues: Dict[str, _SessionQueue] = {}
_queues_guard = threading.Lock()


def _queue_for(session_id: str) -> _SessionQueue:
    with _queues_guard:
        q = _queues.get(session_id)
        if q is None:
            q = _SessionQueue()
            _queues[session_id] = q
        return q


@contextmanager
def session_turn(session_id: str) -> Iterator[None]:
    """Run one task at a time for this session, in arrival order."""
    with _queue_for(session_id or "default").turn():
        yield


def _clip(text: str, limit: int = 300) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[:limit] + "…"


def format_continuity_block(messages: List[dict]) -> str:
    """Pure formatter: recent tasks from stored history. Empty in, empty out."""
    if not messages:
        return ""
    lines = [
        "## Відновлення контексту (попередня сесія існує)",
        "Це останні завдання і відповіді з бази, прочитані на старті цього "
        "ходу — вони переживають сон і перезапуск. Якщо Руслана посилається "
        "на попереднє завдання («повтори», «те саме», «не вийшло»), бери його "
        "звідси і з історії нижче. Не кажи, що попередньої сесії не бачиш, "
        "поки цей блок непорожній; питай тільки коли справді неоднозначно, "
        "яке саме завдання вона має на увазі.",
    ]
    for m in messages:
        role = "Руслана" if m.get("role") == "user" else "Я"
        when = f" [{m['timestamp']}]" if m.get("timestamp") else ""
        lines.append(f"- {role}{when}: {_clip(m.get('content', ''))}")
    return "\n".join(lines)


def build_continuity_block(session_id: str, limit: int = 16) -> str:
    """Read recent tasks from the DB. Never raises: no DB, no block."""
    try:
        from core.db import load_recent_messages
        return format_continuity_block(load_recent_messages(session_id, limit=limit))
    except Exception as e:  # continuity must not break the reply
        logger.warning("continuity block unavailable: %s", e)
        return ""
