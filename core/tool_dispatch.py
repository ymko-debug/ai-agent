"""
core/tool_dispatch.py — tool execution: sanitize/captcha helpers, cached
search, skill subprocess runner, and dispatch_tool.

Moved verbatim from core/agent.py (split, 2026-12-17). Named
tool_dispatch (not tools) to avoid confusion with core/chat_tools.py and
core/tool_log.py. Re-exported from core.agent.
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from core.browser import run_browser_action, scrape_url_with_playwright
from core.config import SCRAPE_CHAR_LIMIT
from core.db import get_cached_search, save_cached_search
from core.search import search_web

logger = logging.getLogger(__name__)


SKILLS_DIR         = Path("skills")

# Tools that receive untrusted external content — sanitize outputs
_WEB_TOOLS = {"browse", "scrape_url", "web_search"}

# Sites known to aggressively block automation — skip browser, use web_search
BROWSER_BLOCKLIST = [
    "skyscanner.com", "kayak.com", "expedia.com",
    "booking.com", "tripadvisor.com", "hotels.com",
    "google.com/travel", "google.com/flights",
]

# Strings that indicate a CAPTCHA or bot-block page
CAPTCHA_SIGNALS = [
    "captcha", "are you a robot", "press & hold", "press and hold",
    "cloudflare", "i'm not a robot", "verify you are human",
    "security check", "access denied", "bot detection",
    "unusual traffic", "please verify", "checking your browser",
]

# Strings that should never be saved to the search cache
INVALID_CACHE_SIGNALS = CAPTCHA_SIGNALS + [
    "403 forbidden", "404 not found", "page not found",
    "error occurred", "service unavailable",
]

# ---------------------------------------------------------------------------
# Prompt injection sanitization
# ---------------------------------------------------------------------------

INJECTION_RE = re.compile(r"<toolcall>.*?</toolcall>", re.DOTALL | re.IGNORECASE)


def sanitize_tool_output(tool_name: str, raw: str) -> str:
    if tool_name not in _WEB_TOOLS:
        return str(raw)
    cleaned = INJECTION_RE.sub("[removed]", str(raw))
    # Hard length cap only for browser/scrape — Tavily snippets are short
    if tool_name in ("browse", "scrape_url") and len(cleaned) > SCRAPE_CHAR_LIMIT:
        cleaned = cleaned[:SCRAPE_CHAR_LIMIT] + "\n\n[Page truncated — ask to continue reading if needed]"
    return cleaned


# ---------------------------------------------------------------------------
# CAPTCHA / bad content detection
# ---------------------------------------------------------------------------

def _is_captcha_or_blocked(text: str) -> bool:
    lower = text.lower()
    return any(s in lower for s in CAPTCHA_SIGNALS)


def _is_blocked_site(url: str) -> bool:
    return any(blocked in url.lower() for blocked in BROWSER_BLOCKLIST)


# ---------------------------------------------------------------------------
# Cache guard — never save CAPTCHA or error pages
# ---------------------------------------------------------------------------

def _cached_search_web(query: str, max_results: int = 4) -> str | None:
    cached = get_cached_search(query, ttl_hours=1)
    if cached:
        # Validate cache isn't a CAPTCHA or error page
        if _is_captcha_or_blocked(cached) or any(s in cached.lower() for s in INVALID_CACHE_SIGNALS):
            logger.warning("Stale/invalid content in cache for: %s — purging", query[:60])
            save_cached_search(query, "")   # overwrite with empty to expire it
            cached = None
        else:
            logger.debug("Cache hit: %s", query[:60])
            return cached

    result = search_web(query, max_results=max_results)
    # Only cache clean results
    if result and not _is_captcha_or_blocked(result):
        save_cached_search(query, result)
    return result


# ---------------------------------------------------------------------------
# Tool result validation — SOFTER version to prevent infinite retry spirals
# ---------------------------------------------------------------------------

def _result_is_sufficient(query: str, tool_name: str, result: str) -> bool:
    """
    Returns False only when the result is clearly empty or a CAPTCHA block.
    Does NOT call the LLM for a YES/NO check — that was causing spiral loops
    where partial results were repeatedly retried instead of synthesised.
    Claude is smart enough to decide when to stop searching on its own.
    """
    if tool_name not in _WEB_TOOLS:
        return True
    if len(result.strip()) < 40:
        return False
    if _is_captcha_or_blocked(result):
        return False
    return True   # let Claude decide if the content is good enough

# ---------------------------------------------------------------------------
# Skill execution
# ---------------------------------------------------------------------------

def execute_skill(skill_name: str, input_data: dict) -> dict:
    """
    Run a skill in a CHILD PROCESS instead of the current process.
    - Isolates all skill code from the agent process
    - 30-second hard timeout kills runaway skills
    - Skill crashes cannot corrupt agent state
    - Output is JSON via stdout — clean interface
    """
    candidates = [
        SKILLS_DIR / f"{skill_name}.py",
        SKILLS_DIR / f"tools_{skill_name}.py",
    ]
    skill_path = next((p for p in candidates if p.exists()), None)

    if not skill_path:
        return {"error": f"Skill '{skill_name}' not found in {SKILLS_DIR}"}

    # Each skill receives input_data via stdin as JSON
    # Each skill must print its result as JSON to stdout
    # Wrapper script handles the run() call cleanly
    wrapper = f"""
import sys, json
sys.path.insert(0, '.')
import importlib.util
spec = importlib.util.spec_from_file_location("skill", r"{skill_path}")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
input_data = json.loads(sys.stdin.read())
result = module.run(input_data)
print(json.dumps(result if isinstance(result, dict) else {{"result": result}}))
"""
    try:
        proc = subprocess.run(
            [sys.executable, "-c", wrapper],
            input=json.dumps(input_data),
            capture_output=True,
            text=True,
            timeout=30,                    # hard kill after 30s
        )
        if proc.returncode != 0:
            logger.warning(f"Skill {skill_name} exited {proc.returncode}: {proc.stderr[:200]}")
            return {"error": f"Skill exited with code {proc.returncode}", 
                    "stderr": proc.stderr[:200]}
        
        stdout = proc.stdout.strip()
        if not stdout:
            return {"error": "Skill produced no output"}

        return json.loads(stdout)

    except subprocess.TimeoutExpired:
        logger.warning(f"Skill {skill_name} timed out after 30s")
        return {"error": f"Skill '{skill_name}' timed out after 30 seconds"}
    except json.JSONDecodeError as e:
        logger.warning(f"Skill {skill_name} output was not valid JSON: {proc.stdout[:100]}")
        return {"result": proc.stdout.strip()}   # return raw if not JSON
    except Exception as e:
        logger.warning(f"Skill execution failed: {e}")
        return {"error": f"Skill execution failed: {e}"}


# ---------------------------------------------------------------------------
# Tool dispatcher
# ---------------------------------------------------------------------------

def dispatch_tool(tool_name: str, tool_input: dict, session_id: str) -> Any:

    # ── Browse: check blocklist + CAPTCHA fallback ───────────────────────────
    if tool_name == "browse":
        url = tool_input.get("url", "")
        if _is_blocked_site(url):
            logger.info("Blocked site %s — routing to web_search fallback", url)
            domain  = re.sub(r"https?://", "", url).split("/")[0]
            fallback = _cached_search_web(f"{domain} {tool_input.get('query', '')}")
            return {"result": fallback, "note": f"Browser blocklist — used web_search for {domain}"}
        # Pass the full tool_input dict so run_browser_action has everything (target, text, etc)
        # We ensure basic defaults exist to prevent KeyErrors in browser.py
        browser_intent = {
            "action":      tool_input.get("action", "navigate"),
            "url":         tool_input.get("url", ""),
            "target":      tool_input.get("target", ""),
            "text":        tool_input.get("text", ""),
            "query":       tool_input.get("query", ""),
            "press_enter": tool_input.get("press_enter", False),
        }
        result = run_browser_action(browser_intent, session_id=session_id)
        # CAPTCHA fallback
        if isinstance(result, str) and _is_captcha_or_blocked(result):
            logger.info("CAPTCHA detected on %s — falling back to web_search", url)
            domain   = re.sub(r"https?://", "", url).split("/")[0]
            fallback = _cached_search_web(f"site info {domain} {tool_input.get('query', '')}")
            return {
                "result":  fallback or "No fallback results available.",
                "warning": f"CAPTCHA on {url} — results are from web_search fallback, not live page.",
            }
        return result

    # ── Scrape: CAPTCHA check ────────────────────────────────────────────────
    if tool_name == "scrape_url":
        url    = tool_input.get("url", "")
        result = scrape_url_with_playwright(url, session_id=session_id)
        if isinstance(result, str) and _is_captcha_or_blocked(result):
            logger.info("CAPTCHA on scrape_url %s — falling back to web_search", url)
            return {
                "result":  _cached_search_web(url) or "No fallback available.",
                "warning": f"CAPTCHA on {url} — used web_search fallback.",
            }
        return result

    if tool_name == "web_search":
        return _cached_search_web(tool_input.get("query", ""))

    if tool_name == "run_skill":
        skill_name = tool_input.get("skill_name", "")
        input_data = tool_input.get("input_data", {})
        # Pass session_id in input_data to isolate Playwright state in subprocess
        result = execute_skill(skill_name, {**input_data, "session_id": session_id})
        # ── Structured Result Contract ────────────────────────────────────
        # Validate skill outcome instead of blindly trusting content checks
        inner = result.get("result", result) if isinstance(result, dict) else result
        if isinstance(inner, dict) and not inner.get("success", True):
            error_msg = inner.get("result", inner.get("error", "unknown"))
            retry_hint = inner.get("retry_hint", "")
            logger.warning("Skill '%s' failed: %s", tool_input.get("skill_name"), error_msg)
            return {"success": False, "error": error_msg, "retry_hint": retry_hint}
        return result
        # ─────────────────────────────────────────────────────────────────

    if tool_name == "updatecorememory":
        from core.db import upsert_memory_with_embedding, NS_USER
        ns        = tool_input.get("namespace", NS_USER)
        key       = tool_input.get("key", "").strip()
        value     = tool_input.get("value", "").strip()
        confidence = float(tool_input.get("confidence", 0.9))
        source    = tool_input.get("source", "llm_explicit")
        expires_days = tool_input.get("expires_days", None)

        if not key or not value:
            return {"error": "key and value are required"}

        success = upsert_memory_with_embedding(
            namespace=ns, key=key, value=value,
            source=source, confidence=confidence,
            session_id=session_id,
            expires_days=int(expires_days) if expires_days else None
        )
        if success:
            return {"success": True, "namespace": ns, "key": key}
        else:
            return {"error": f"Write blocked — confidence {confidence} too low for namespace '{ns}'"}

    if tool_name == "listcorememory":
        from core.db import get_core_memory
        entries = get_core_memory()

        if not entries:
            return "Memory is empty."

        from core.memory import expiry_date_str
        grouped = {}
        for e in entries:
            grouped.setdefault(e["namespace"], []).append(e)

        lines = []
        for ns_key in sorted(grouped.keys()):
            lines.append(f"\n[{ns_key}]")
            for e in grouped[ns_key]:
                exp_date = expiry_date_str(e.get("expires_at"))
                exp = f", expires {exp_date}" if exp_date else ""
                lines.append(
                    f"  {e['key']} = {e['value']}  "
                    f"(conf={e['confidence']:.2f}, src={e['source']}{exp})"
                )
        return "\n".join(lines)

    if tool_name == "deletecorememory":
        from core.memory import delete_core_memory
        from core.db import NS_USER
        ns  = tool_input.get("namespace", NS_USER)
        key = tool_input.get("key", "").strip()
        if not key:
            return {"error": "key is required"}
        deleted = delete_core_memory(ns, key)
        if deleted:
            return {"success": True, "namespace": ns, "key": key}
        else:
            return {"error": f"No entry found for [{ns}] {key}"}

    return {"error": f"Unknown tool: {tool_name}"}
