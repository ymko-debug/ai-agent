"""
core/legacy_loop.py — legacy text-<toolcall> agentic loop.

Moved verbatim from core/agent.py (split, 2026-12-17), NOT deleted: the
conversation path no longer uses it (core/runner.py via route_llm does),
but tests still reference it. Re-exported from core.agent. Deleting it is
a separate, later decision.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Dict, List, Optional

from core.config import MAX_TOOL_ROUNDS, MAX_TOOL_ROUNDS_COMPLEX, MAX_TOOLS_PER_ROUND
from core.llm import route_llm
from core.planner import _is_complex_task
from core.prompt import build_system_prompt
from core.signals import is_stopped
from core.tool_dispatch import _result_is_sufficient, dispatch_tool, sanitize_tool_output

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Agentic loop
# ---------------------------------------------------------------------------

TOOL_CALL_RE = re.compile(r"<toolcall>\s*(\{.*?\})\s*</toolcall>", re.DOTALL)


def agentic_loop(
    messages:          List[Dict],
    system_prompt:     str,
    provider_override: Optional[str],
    session_id:        str,
    original_prompt:   str = "",
    is_complex:        bool = False,
) -> tuple[str, str]:
    """Returns (final_answer, provider_used)."""
    max_rounds    = MAX_TOOL_ROUNDS_COMPLEX if is_complex else MAX_TOOL_ROUNDS
    conversation  = list(messages)
    provider_used = "Unknown"
    answer        = ""
    tool_matches  = []
    # ── Per-Tool Attempt Cap (Circuit Breaker) ───────────────────────
    # Local variable — resets fresh for every agentic_loop invocation
    _breaker_counts: Dict[str, int] = {}
    # ────────────────────────────────────────────────────────────────

    for round_num in range(max_rounds):

        # Check stop flag before each round
        if is_stopped(session_id):
            logger.info("Stop flag set — exiting agentic loop at round %d", round_num)
            return (
                answer or "⏹️ Task stopped by user.",
                provider_used,
            )

        # Context-aware memory hints (RC14/RC16)
        # Round 0 = Tool planning/Procedure focus
        # Subsequent rounds = Result synthesis/Preference focus
        # NEW: use signal-based detection for more precise hints
        is_tool_planning = bool(tool_matches) or _is_complex_task(original_prompt)
        m_types = ["procedure", "fact"] if is_tool_planning else ["preference", "fact"]
        active_prompt = build_system_prompt(session_id, current_query=original_prompt, memory_types=m_types)

        full_messages = [{"role": "system", "content": active_prompt}] + conversation
        override      = None if provider_override in (None, "Auto (Default)") else provider_override
        answer, provider_used = route_llm(
            full_messages, task_type="general", provider_override=override
        )

        tool_matches = TOOL_CALL_RE.findall(answer)
        if not tool_matches:
            return answer, provider_used   # final answer — no tools needed

        # Cap tool calls per round — prevents Claude from issuing 10 calls at once
        if len(tool_matches) > MAX_TOOLS_PER_ROUND:
            logger.info(
                "Capping tool calls: %d → %d per round", len(tool_matches), MAX_TOOLS_PER_ROUND
            )
            tool_matches = tool_matches[:MAX_TOOLS_PER_ROUND]

        tool_results: List[str] = []

        # ── Per-Tool Attempt Cap (Circuit Breaker) ───────────────────────
        tool_attempt_counts = _breaker_counts  # Defined at task start
        # ────────────────────────────────────────────────────────────────

        for raw in tool_matches:

            # Check stop flag between tool executions too
            if is_stopped(session_id):
                tool_results.append("[Task stopped by user — no further tools executed]")
                break

            try:
                parsed     = json.loads(raw)
                tool_name  = parsed.get("tool", "")
                tool_input = parsed.get("input", {})
            except json.JSONDecodeError as e:
                tool_results.append(f"[Tool parse error: {e} — raw: {raw[:100]}]")
                continue

            # ── Circuit Breaker: same tool called 3+ times = STOP ────────
            tool_key = f"{tool_name}:{tool_input.get('skill_name', tool_input.get('url', tool_input.get('key', str(tool_input)[:40])))}"
            tool_attempt_counts[tool_key] = tool_attempt_counts.get(tool_key, 0) + 1
            if tool_attempt_counts[tool_key] > 2:
                blocked_msg = (
                    f"🛑 Task blocked: '{tool_name}' attempted {tool_attempt_counts[tool_key]} times "
                    f"without success. Human action required."
                )
                logger.warning(blocked_msg)
                tool_results.append(f"[Tool: {tool_name}]\n{blocked_msg}")
                continue
            # ────────────────────────────────────────────────────────────

            logger.info("Round %d — %s(%s)", round_num + 1, tool_name,
                        json.dumps(tool_input)[:120])

            result      = dispatch_tool(tool_name, tool_input, session_id)
            safe_result = sanitize_tool_output(tool_name, json.dumps(result, ensure_ascii=False))

            # Softer validation — only flag truly empty or CAPTCHA results
            if not _result_is_sufficient(original_prompt or tool_input.get("query", ""),
                                         tool_name, safe_result):
                logger.info("Empty/blocked result from %s", tool_name)
                safe_result += (
                    "\n\n[Note: this result appears empty or blocked. "
                    "Synthesise what you have from other sources if available.]"
                )

            tool_results.append(f"[Tool: {tool_name}]\n{safe_result}")

        conversation.append({"role": "assistant", "content": answer})
        conversation.append({
            "role":    "user",
            "content": (
                "[Tool results — use these to continue your answer. "
                "If results are partial, synthesise the best answer you can "
                "rather than retrying indefinitely.]\n\n"
                + "\n\n".join(tool_results)
            ),
        })

    logger.warning("MAX_TOOL_ROUNDS (%d) reached — session %s", max_rounds, session_id)
    return answer or "Agent reached the maximum tool-call rounds without a final answer.", provider_used
