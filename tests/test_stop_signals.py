"""Stop flags: one registry in core.signals (agent.py split, 2026-12-17).

Regression covered: cleanup_session used to evict from core.signals'
registry while request_stop/is_stopped used core.agent's separate
registry, so cleanup never cleared the real flag.
"""
import core.agent as agent_mod
from core import signals


def test_cleanup_session_clears_the_flag_request_stop_set():
    sid = "test-stop-cleanup"
    agent_mod.request_stop(sid)
    assert agent_mod.is_stopped(sid) is True
    assert signals.is_stopped(sid) is True  # same registry
    agent_mod.cleanup_session(sid)
    assert agent_mod.is_stopped(sid) is False
    assert sid not in signals._stop_flags


def test_clear_stop_and_old_signal_names_share_registry():
    sid = "test-stop-clear"
    signals.set_stop_flag(sid)
    assert agent_mod.is_stopped(sid) is True
    agent_mod.clear_stop(sid)
    assert signals.is_stopped(sid) is False
    signals.evict_stop_flag(sid)
    assert sid not in signals._stop_flags
