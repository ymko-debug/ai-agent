"""
core/planner.py — optional explicit planner for complex tasks.

Moved verbatim from core/agent.py (split, 2026-12-17). Re-exported from
core.agent, so existing imports keep working. Tests that patch the LLM
call must patch core.planner.route_llm (where it is now resolved).
"""

from __future__ import annotations

import logging
from typing import Dict, List, Optional

from core.llm import route_llm

logger = logging.getLogger(__name__)


# Complex task signals — trigger explicit planner
_COMPLEX_SIGNALS = [
    "research", "compare", "analyse", "analyze", "competitors",
    "find all", "list all", "summarize", "build a report",
    "step by step", "multiple", "each", "for every",
    "register", "signup", "login", "fill", "form",
]

# ---------------------------------------------------------------------------
# Optional explicit planner for complex tasks
# ---------------------------------------------------------------------------

def _is_complex_task(prompt: str) -> bool:
    return any(s in prompt.strip().lower() for s in _COMPLEX_SIGNALS)


def _run_fast_planner(prompt: str, actions_list: str) -> str:
    """Standard Flash-Lite planner for short/new sessions."""
    try:
        plan, _ = route_llm(
            [{"role": "user", "content": (
                f'Plan how to complete: "{prompt}"\n\n'
                f"Available actions:\n{actions_list}\n\n"
                "Write a numbered plan (max 5 steps). Do NOT execute — only plan."
            )}],
            task_type="planner",
        )
        # Discard conversational non-plans — these are the RC2 symptom outputs
        _PLAN_POISON = ["i need more", "please tell me", "could you please", "what would you like", "clarify"]
        if any(s in plan.lower() for s in _PLAN_POISON):
            logger.warning("Planner returned conversational output (system prompt leak?): %s", plan[:80])
            return ""   # treat as no plan rather than injecting bad instructions
        return plan
    except Exception:
        return ""


def _run_deep_planner(prompt: str, actions_list: str, session_id: str, history: Optional[List[Dict]] = None) -> str:
    """
    Deep planner for high-context tasks.
    Uses Nemotron 1M window — accounts for full session context.
    """
    from core.db import load_history, get_core_memory
    from core.memory import get_session_summary

    if history is None:
        history = load_history(session_id, limit=50)
    memory_facts  = get_core_memory()
    prior_summary = get_session_summary(session_id)

    # Build context — include prior summary so compressed history isn't lost
    summary_block = f"PRIOR SUMMARY:\n{prior_summary}\n\n" if prior_summary else ""
    history_text  = "\n".join(
        f"{m['role'].upper()}: {m['content'][:300]}" for m in history
    )
    memory_text   = "\n".join(
        f"{f['namespace']}:{f['key']} = {f['value']}" for f in memory_facts
        if f['namespace'] in ('user', 'task')
    )

    try:
        plan, _ = route_llm([{"role": "user", "content": (
            f"{summary_block}"
            f"MEMORY:\n{memory_text}\n\n"
            f"RECENT CONVERSATION:\n{history_text}\n\n"
            f"TASK: {prompt}\n\n"
            f"AVAILABLE ACTIONS:\n{actions_list}\n\n"
            f"Do NOT execute — only plan."
        )}], task_type="deep_plan")
        # Discard conversational non-plans — these are the RC2 symptom outputs
        _PLAN_POISON = ["i need more", "please tell me", "could you please", "what would you like", "clarify"]
        if any(s in plan.lower() for s in _PLAN_POISON):
            logger.warning("Planner returned conversational output (system prompt leak?): %s", plan[:80])
            return ""   # treat as no plan rather than injecting bad instructions
        return plan
    except Exception as e:
        logger.warning("Deep planner failed, falling back to fast planner: %s", e)
        return _run_fast_planner(prompt, actions_list)


def _run_planner(prompt: str, actions_list: str, session_id: str = "") -> str:
    """Routes to deep or fast planner based on available context volume."""
    if session_id:
        from core.db import load_history
        from core.memory import estimate_tokens, get_session_summary
        history       = load_history(session_id, limit=50)
        prior_summary = get_session_summary(session_id)
        # Token estimate of available context
        context_tokens = estimate_tokens(history) + len(prior_summary) // 4
        
        # LOWER THRESHOLD (500) or COMPLEX TASK triggers the deep planner (Nemotron)
        if _is_complex_task(prompt) or context_tokens > 500:
            return _run_deep_planner(prompt, actions_list, session_id, history=history)

    return _run_fast_planner(prompt, actions_list)
