"""
core/agent.py — conversation entry point (process_user_message).

Split 2026-12-17 (behavior-preserving): planner → core/planner.py,
prompt assembly → core/prompt.py, tool execution → core/tool_dispatch.py,
fact extraction → core/extraction.py, legacy text-toolcall loop →
core/legacy_loop.py, stop flags → core/signals.py (single registry;
cleanup_session now clears the same flag request_stop/is_stopped use —
before, it evicted from a different registry and did nothing).

All moved names are re-exported below, so main.py / telegram_bot.py /
whatsapp.py / tests importing from core.agent keep working unchanged.
process_user_message resolves build_system_prompt, build_actions_list,
_run_planner, safe_extract_core_facts, route_llm etc. via this module's
globals, so patching core.agent.<name> still affects it.
"""

from __future__ import annotations

import logging
import re
import threading
from typing import Any, Dict, Optional

from core.browser import run_browser_action, scrape_url_with_playwright
from core.config import (
    DAILY_CALL_LIMIT,
    HISTORY_LIMIT,
    MAX_HISTORY_CHARS,
    SUMMARIZE_THRESHOLD,
)
from core.db import is_over_daily_limit, load_history, log_call
from core.extraction import (  # noqa: F401  (re-exported)
    IDENTITY_SIGNALS,
    RICH_CONTENT_SIGNALS,
    SKIP_EXTRACTION_PATTERNS,
    STRUCTURED_DATA_SIGNALS,
    safe_extract_core_facts,
    should_extract,
)
from core.legacy_loop import TOOL_CALL_RE, agentic_loop  # noqa: F401
from core.llm import route_llm
from core.memory import (  # noqa: F401  (maybe_summarize_session used below)
    extract_core_facts,
    format_memory_by_namespace,
    get_session_summary,
    maybe_summarize_session,
)
from core.planner import (  # noqa: F401  (re-exported)
    _COMPLEX_SIGNALS,
    _is_complex_task,
    _run_deep_planner,
    _run_fast_planner,
    _run_planner,
)
from core.prompt import TOOLS_REGISTRY, build_actions_list, build_system_prompt  # noqa: F401
from core.search import detect_browser_intent, needs_search
from core.signals import (  # noqa: F401  (re-exported)
    cleanup_session,
    clear_stop,
    get_stop_flag,
    is_stopped,
    request_stop,
)
from core.tool_dispatch import (  # noqa: F401  (re-exported)
    BROWSER_BLOCKLIST,
    CAPTCHA_SIGNALS,
    INJECTION_RE,
    INVALID_CACHE_SIGNALS,
    SKILLS_DIR,
    _WEB_TOOLS,
    _cached_search_web,
    _is_blocked_site,
    _is_captcha_or_blocked,
    _result_is_sufficient,
    dispatch_tool,
    execute_skill,
    sanitize_tool_output,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Main entry point — called by app.py
# ---------------------------------------------------------------------------

def _process_user_message(
    prompt:            str,
    session_id:        str,
    use_search:        bool = True,
    provider_override: Optional[str] = None,
) -> Dict[str, Any]:

    # Reset stop flag for new task
    clear_stop(session_id)

    if is_over_daily_limit():
        return {"answer": f"Daily call limit ({DAILY_CALL_LIMIT}) reached. Resets at midnight.",
                "provider": "Blocked", "search_label": "⛔ limit"}

    from core.run_log import handle_run_log_command
    _rlog = handle_run_log_command(prompt)
    if _rlog is not None:
        return _rlog
    from core.tool_log import handle_tool_log_command
    _tlog = handle_tool_log_command(prompt)
    if _tlog is not None:
        return _tlog
    from core.background import handle_proposals_command
    _prop = handle_proposals_command(prompt)
    if _prop is not None:
        return _prop

    # ── Corrections journal ("поправка: ...", "журнал поправок") ──────────
    from core.corrections import handle_correction_command
    _corr = handle_correction_command(prompt)
    if _corr is not None:
        return _corr

    # ── Index test command ("індекси тест", approved 22 Dec 2026) ──
    if re.match(r"^\s*індекси\s+тест\s*[.!]?\s*$", prompt, re.IGNORECASE):
        from core.index_events import weekly_check
        from datetime import date as _date
        _txt = weekly_check(today=_date.today(), force=True)
        return {"answer": _txt or ("✅ Тест індексного моніторингу виконано сьогодні: "
                "майбутніх оголошених змін індексів не знайдено. "
                "Постійний розклад лишається понеділок."),
                "provider": "Index monitor", "search_label": "📅 індекси тест"}

    # ── Gate-check command ("відсів: Company (TICKER), ...") ───────────────
    from core.gate_check import parse_companies, run_gate_check, USAGE
    _gate_companies = parse_companies(prompt)
    if _gate_companies is not None:
        if not _gate_companies:
            return {"answer": USAGE, "provider": "Gate-check",
                    "search_label": "🔍 відсів"}
        result = run_gate_check(_gate_companies)
        log_call(result["provider"])
        return result

    # ── HITL: Check for active task first ──────────────────────────────
    from core.db import get_active_task, clear_active_task, save_active_task
    active = get_active_task(session_id)
    RESUME_WORDS = r"^(continue|proceed|go ahead|yes|do it|try again|ok|okay|next)[\s!.]*$"

    if active and re.match(RESUME_WORDS, prompt.strip(), re.IGNORECASE):
        logger.info("HITL: Resuming task '%s' for session %s", active['task_type'], session_id)
        # Execute the saved skill again
        result = execute_skill(active["task_type"], active["task_input"])
        inner  = result.get("result", result) if isinstance(result, dict) else result

        # Clear if success
        if isinstance(inner, dict) and inner.get("success"):
            clear_active_task(session_id)
            # Re-format (copying logic from router for consistency)
            ev     = ", ".join(inner.get("evidence", ["completed"]))
            return {
                "answer": f"✅ Resumed and succeeded!\n\n**Evidence:** {ev}",
                "provider": "HITL Resume",
                "search_label": "🎯 resumed",
            }
        
        # If still failing, keep it active (or update if skill changed internal state)
        return {
            "answer": f"❌ Resumption failed: {inner.get('error') if isinstance(inner, dict) else str(inner)}",
            "provider": "HITL Resume",
            "search_label": "🛑 resume fail",
        }

    # ── Parallel pre-processing ─────────────────────────────────────────────
    # Summarize, plan, and search/browse run concurrently in a thread pool.
    # This turns total time from sum(all) → max(longest single task).
    import concurrent.futures

    # Browser intent detection is instant (pure regex) — run synchronously
    intent = detect_browser_intent(prompt)

    # Build system prompt + actions list (fast, needed by planner)
    system_prompt = build_system_prompt(session_id, current_query=prompt, memory_types=["procedure", "fact"])
    actions_list  = build_actions_list()

    # ── Thread-safe worker functions ──────────────────────────────────────
    def _worker_summarize():
        """Layer 2: rolling summarisation (LLM call, 2-8s)."""
        if is_stopped(session_id):
            return
        try:
            maybe_summarize_session(session_id, route_llm, token_threshold=SUMMARIZE_THRESHOLD)
        except Exception as e:
            logger.error("Summarization worker failed: %s", e)

    def _worker_plan():
        """Optional explicit planner for complex tasks (LLM call, 2-5s)."""
        if is_stopped(session_id):
            return ""
        if _is_complex_task(prompt):
            logger.info("Complex task — running planner: %s", prompt[:80])
            return _run_planner(prompt, actions_list, session_id=session_id)
        return ""

    def _worker_search():
        """Web search, browser action, or registry scrape (network, 1-15s)."""
        if is_stopped(session_id):
            return "", False, False

        context     = ""
        search_ran  = False
        browser_ran = False

        # Browser action (if intent detected)
        if intent["action"]:
            browser_ran    = True
            search_ran     = True
            browser_result = run_browser_action(intent, session_id=session_id)
            if _is_captcha_or_blocked(str(browser_result)):
                browser_result = _cached_search_web(intent.get("url", prompt)) or browser_result
            context = (
                f"\n\n[Browser action — {intent['action']}]\n\n"
                f"{browser_result}\n\n[End of browser result]"
            )
        # Web search (if no browser intent)
        elif use_search and needs_search(prompt):
            results = _cached_search_web(prompt)
            if results:
                search_ran = True
                context = (
                    f'\n\n[Web search results for: "{prompt}"]\n\n{results}\n\n'
                    "[End of search results. Use these to inform your answer.]"
                )

        # Public business registry scraping
        if not browser_ran and not is_stopped(session_id) and any(w in prompt.lower() for w in [
            "business", "businesses", "company", "companies", "owner", "owners",
            "registered", "incorporated", "restaurant", "shop", "store", "find", "list"
        ]):
            portal = _cached_search_web(
                f"public business registry database official {prompt}", max_results=3
            )
            if portal:
                for url in re.findall(r"Source:\s*(https?://\S+)", portal):
                    if any(x in url.lower() for x in [
                        ".gov", "sos.", "secretary", "corporations", "bizfile",
                        "sunbiz", "opencorporates", "companieshouse", "abr.business"
                    ]):
                        scraped = scrape_url_with_playwright(url, session_id=session_id)
                        if scraped and not _is_captcha_or_blocked(scraped):
                            search_ran  = True
                            context += (
                                f"\n\n[Public registry — {url}]\n"
                                "Owner/agent names are legal public disclosures.\n\n"
                                f"{scraped}\n\n[End of registry data]"
                            )
                        break

        return context, search_ran, browser_ran

    # ── Launch pre-flight workers in parallel (non-blocking) ───────────────
    executor = concurrent.futures.ThreadPoolExecutor(max_workers=3)
    f_summarize = executor.submit(_worker_summarize)
    f_plan      = executor.submit(_worker_plan)
    f_search    = executor.submit(_worker_search)

    # Search is the critical path; plan is optional enrichment
    done, _ = concurrent.futures.wait([f_summarize, f_search], timeout=15.0)
    
    _plan_timeout = 25.0 if _is_complex_task(prompt) else 10.0
    plan_done, _ = concurrent.futures.wait([f_plan], timeout=_plan_timeout)

    # Clean up immediately without blocking the response
    executor.shutdown(wait=False)

    # Final stop check after workers finish or timeout
    if is_stopped(session_id):
        return {"answer": "⏹️ Task stopped by user.", "provider": "System", "search_label": ""}

    # ── Safe result retrieval ─────────────────────────────────────────────
    # Planner worker (optional)
    plan_result = ""
    if f_plan in plan_done:
        try:
            # Short timeout here as it should already be done or cancelled
            plan_result = f_plan.result(timeout=0.1) or ""
        except Exception as e:
            logger.warning("Planner worker failed or timed out: %s", e)

    plan_context = f"\n\n[Task plan — follow these steps]\n{plan_result}\n[End of plan]" if plan_result else ""

    # Search worker (critical path)
    search_context = ""
    search_ran     = False
    browser_ran    = False
    if f_search in done:
        try:
            search_context, search_ran, browser_ran = f_search.result(timeout=0.1)
        except Exception as e:
            logger.warning("Search worker failed or timed out: %s", e)
    else:
        logger.warning("Search worker timed out (15s deadline)")

    # Layer 1: working memory
    raw_history  = load_history(session_id, limit=HISTORY_LIMIT)
    api_messages = [{"role": m["role"], "content": m["content"]} for m in raw_history]
    if api_messages and api_messages[-1]["role"] == "user" and api_messages[-1]["content"] == prompt:
        api_messages = api_messages[:-1]

    MAX_CHARS = MAX_HISTORY_CHARS
    total = sum(len(m["content"]) for m in api_messages)
    while total > MAX_CHARS and len(api_messages) > 1:
        removed = api_messages.pop(0)
        total  -= len(removed["content"])

    if plan_result and not is_stopped(session_id):
        user_content = (f"[Task plan — follow these steps]\n{plan_result}"
                        f"\n[End of plan]\n\nUSER REQUEST:\n"
                        + prompt + (search_context or ""))
    else:
        user_content = prompt + (search_context or "")
    api_messages.append({"role": "user", "content": user_content})

    # Single runner path (core/runner.py via route_llm): GLM primary,
    # Kimi fallback with tools, guards, run log. The old agentic_loop
    # text-toolcall cycle no longer serves the conversation.
    channel = ("telegram" if session_id.startswith("tg_")
               else "whatsapp" if session_id.startswith("wa_") else "web")
    override = None if provider_override in (None, "Auto (Default)",
                                              "Auto Default") else provider_override
    answer, provider = route_llm(
        [{"role": "system", "content": system_prompt}] + api_messages,
        task_type="general", provider_override=override, channel=channel)

    log_call(provider)
    # Fire-and-forget: extract core facts in background so the answer
    # is delivered immediately instead of blocking for 1-5s
    _skill_ok = False # General loop extraction doesn't have a 'skill_success' context yet
    threading.Thread(
        target=lambda: safe_extract_core_facts(prompt, answer, session_id, from_skill_success=_skill_ok),
        daemon=True,
    ).start()

    return {
        "answer":       answer,
        "provider":     provider,
        "search_label": "🌐 browser" if browser_ran else ("🔍 searched" if search_ran else "💭 no search"),
    }


def process_user_message(prompt, session_id, use_search=True,
                         provider_override=None):
    """Entry point. Marks live-conversation activity so daytime
    background work yields while Ruslana is talking to the agent.
    One task at a time per session, in arrival order: parallel tasks
    overwrote each other's sheet writes (29 Dec 2026, row 32)."""
    from core.session_continuity import session_turn
    from core.signals import conversation_finished, conversation_started
    with session_turn(session_id):
        conversation_started()
        try:
            return _process_user_message(
                prompt=prompt, session_id=session_id, use_search=use_search,
                provider_override=provider_override)
        finally:
            conversation_finished()
