"""
core/signals.py — single stop-flag registry (session_id → threading.Event).

Consolidated 2026-12-17 during the core/agent.py split. Before, there were
two registries: core.agent._stop_flags (used by request_stop / clear_stop /
is_stopped) and core.signals._stop_flags (used only by evict_stop_flag,
which cleanup_session called). So cleanup_session evicted from a registry
nothing else read, and the real flag was never evicted. Now every function
below shares this one registry — that is the one intentional bugfix in the
split; everything else is a verbatim move.

Old names from both modules are kept: set_stop_flag / clear_stop_flag /
evict_stop_flag (signals) and get_stop_flag / request_stop / clear_stop /
cleanup_session (agent, re-exported from core.agent).
"""

import logging
import threading

logger = logging.getLogger(__name__)

# Session ID -> threading.Event
_stop_flags = {}


def get_stop_flag(session_id: str) -> threading.Event:
    if session_id not in _stop_flags:
        _stop_flags[session_id] = threading.Event()
    return _stop_flags[session_id]


def request_stop(session_id: str):
    """Called by app.py STOP button. Signals the loop to exit after current tool."""
    get_stop_flag(session_id).set()
    logger.info("Stop requested for session %s", session_id)


def set_stop_flag(session_id: str):
    get_stop_flag(session_id).set()


def clear_stop(session_id: str):
    """Called at the start of a new task to reset the stop flag."""
    get_stop_flag(session_id).clear()


def clear_stop_flag(session_id: str):
    clear_stop(session_id)


def is_stopped(session_id: str) -> bool:
    if session_id in _stop_flags:
        return _stop_flags[session_id].is_set()
    return False


def evict_stop_flag(session_id: str):
    _stop_flags.pop(session_id, None)


def cleanup_session(session_id: str):
    """Evict the stop flag for a deleted session to prevent memory leak."""
    evict_stop_flag(session_id)
