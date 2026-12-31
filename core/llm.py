# core/llm.py
from __future__ import annotations

import json
import logging
import os
import threading
import time
from datetime import datetime, timezone
from typing import Dict, Generator, List, Optional, Tuple

import anthropic
from openai import OpenAI

from .db import DbConn
from .config import (
    CLAUDE_API_KEY, CLAUDE_MODEL,
    OPENROUTER_API_KEY, TASK_MODEL_MAP,
    OPENROUTER_MODEL_AGENTIC, OPENROUTER_MODEL_CHECKER, OPENROUTER_MODEL_PLANNER,
    NVIDIA_API_KEY, NVIDIA_MODEL, NVIDIA_ANALYTICAL_MODEL,
    NVIDIA_CHAT_MODEL, NVIDIA_ROLES,
    NVIDIA_MAX_TOKENS, NVIDIA_TEMPS,
    MAX_TOKENS, SYSTEM_PROMPT,
    TEST_MODE,
)

logger = logging.getLogger(__name__)

Messages = List[Dict[str, str]]

_trace_lock = threading.Lock()   # module-level lock for thread-safe audit logging

# Injected into NVIDIA calls only — smaller models need explicit tool format reminder
TOOL_FORMAT_REMINDER = """
CRITICAL — when calling a tool output EXACTLY this format, nothing else:
<toolcall>{"tool": "TOOLNAME", "input": {"KEY": "VALUE"}}</toolcall>
Wait for Tool results before writing your final answer.
"""

ROLE_SYSTEM_PROMPTS = {
    "checker": (
        "You are a classifier. Respond with YES, NO, or a single short fact. "
        "Never produce <toolcall> blocks. Never explain. Never ask questions."
    ),
    "planner": (
        "You are a task planner. Output ONLY a numbered list of concrete steps (max 5). "
        "Each step MUST name a specific tool: web_search, browse, run_skill, "
        "updatecorememory. Do NOT ask for clarification. Do NOT say 'I need more info'. "
        "If the task is vague, plan around what you can infer and proceed."
    ),
    "deep_plan": (
        "You are a strategic execution planner with full session context. "
        "Output ONLY a numbered plan (max 7 steps) using the available tools listed below. "
        "Do NOT ask for clarification. Always produce a plan."
    ),
    "synthesis": (
        "You are a synthesis engine. Condense the provided content into a clear, "
        "factual answer. Never produce <toolcall> blocks. Be concise."
    ),
    "summarize": (
        "You are a summarizer. Compress the conversation into 3-5 bullet points "
        "preserving key facts, decisions, and pending tasks. Never produce <toolcall> blocks."
    ),
    "executor": (
        "You are a JSON output engine. Respond ONLY with valid JSON. No prose. No explanation."
    ),
}


def _scope_messages(messages: Messages, task_type: str) -> Messages:
    """
    Replace the system message with a minimal role-specific prompt for
    non-agentic roles. Prevents the full 4k-token agent system prompt from
    leaking into checker, planner, synthesis, and summarize calls.
    """
    role_prompt = ROLE_SYSTEM_PROMPTS.get(task_type)
    if not role_prompt:
        return messages  # general/critical/fallback — keep full agent system prompt
    stripped = [m for m in messages if m.get("role") != "system"]
    return [{"role": "system", "content": role_prompt}] + stripped


class LLMError(Exception):
    pass


# ── Helpers ───────────────────────────────────────────────────────────────────

def extract_system_messages(messages: Messages) -> Tuple[str, Messages]:
    """Split system message from the rest. Returns (system_text, user_messages)."""
    if messages and messages[0].get("role") == "system":
        return messages[0]["content"], messages[1:]
    return SYSTEM_PROMPT, messages


def safe_content(text: str | None, provider: str) -> str:
    """Guard against None content — some free models return null on rate limits."""
    if text is None:
        logger.warning(f"{provider} returned None content, treating as empty string")
        return ""
    return text


def _usage_dict(usage) -> dict:
    """Best-effort usage fields from an OpenAI-shaped response (no secrets)."""
    if usage is None:
        return {}
    out = {}
    for field in ("prompt_tokens", "completion_tokens", "total_tokens"):
        value = getattr(usage, field, None)
        if value is not None:
            out[field] = value
    details = getattr(usage, "completion_tokens_details", None)
    reasoning = getattr(details, "reasoning_tokens", None) if details else None
    if reasoning is not None:
        out["reasoning_tokens"] = reasoning
    return out


def _empty_content_error(provider: str, model: str, resp) -> LLMError:
    """Log why a completion came back empty, then build the error to raise.

    30 Dec 2026: NVIDIA and the OpenRouter fallback both returned None
    content and the code discarded finish_reason/usage, so rate limit vs
    reasoning tokens exhausting max_tokens vs content filter could not be
    told apart after the fact. Never discard them again.
    """
    choice = resp.choices[0] if getattr(resp, "choices", None) else None
    finish_reason = getattr(choice, "finish_reason", None)
    usage = _usage_dict(getattr(resp, "usage", None))
    logger.warning(
        "%s model=%s returned empty content finish_reason=%s usage=%s",
        provider, model, finish_reason, usage or "unavailable")
    return LLMError(
        f"{provider} returned empty content for model {model} "
        f"(finish_reason={finish_reason}, usage={usage or 'unavailable'})")


def _shrink_messages(messages: Messages, max_chars: int = 12000) -> Messages:
    """Smaller retry prompt: keep system, clip long bodies head+tail.

    Used once when the diverse synthesis fallback also fails — a huge
    prompt (memory facts, long document) is itself a suspect when a
    model returns empty, so the retry must not resend it unchanged.
    """
    out = []
    for m in messages:
        content = m.get("content") or ""
        if m.get("role") != "system" and len(content) > max_chars:
            head, tail = max_chars * 2 // 3, max_chars // 3
            content = (content[:head]
                       + "\n…[обрізано для повторної спроби]…\n"
                       + content[-tail:])
        out.append({**m, "content": content})
    return out


# ── Provider call functions ───────────────────────────────────────────────────

def call_claude(messages: Messages) -> str:
    if not CLAUDE_API_KEY:
        raise LLMError("Claude API key missing")
    system_text, user_messages = extract_system_messages(messages)
    client = anthropic.Anthropic(api_key=CLAUDE_API_KEY)
    resp = client.messages.create(
        model=CLAUDE_MODEL,
        max_tokens=MAX_TOKENS,
        system=[
            {
                "type": "text",
                "text": system_text,
                "cache_control": {"type": "ephemeral"},  # prompt caching — 10x cheaper from round 2
            }
        ],
        messages=user_messages,
        timeout=120,
    )
    text = resp.content[0].text if resp.content else None
    if not text:
        usage = getattr(resp, "usage", None)
        logger.warning(
            "Claude model=%s returned empty content stop_reason=%s "
            "input_tokens=%s output_tokens=%s", CLAUDE_MODEL,
            getattr(resp, "stop_reason", None),
            getattr(usage, "input_tokens", None),
            getattr(usage, "output_tokens", None))
        raise LLMError(f"Claude returned empty content for model {CLAUDE_MODEL} "
                       f"(stop_reason={getattr(resp, 'stop_reason', None)})")
    return text


def call_openrouter_model(messages: Messages, model: str,
                          max_tokens: int | None = None) -> str:
    """
    Generic OpenRouter call. Accepts any model string from TASK_MODEL_MAP.
    Replaces the old call_openrouter(strong=True/False) boolean API.
    """
    if not OPENROUTER_API_KEY:
        raise LLMError("OpenRouter API key missing")
    system_text, user_messages = extract_system_messages(messages)
    # max_retries=0: SDK default 2 retries tripled a slow Kimi
    # synthesis timeout into ~7.5 min and blew the nightly budget
    # (31 Dec 2026). Our own fallback chain is the retry.
    client = OpenAI(
        base_url="https://openrouter.ai/api/v1",
        api_key=OPENROUTER_API_KEY,
        timeout=60,
        max_retries=0,
    )
    resp = client.chat.completions.create(
        model=model,
        messages=[{"role": "system", "content": system_text}] + user_messages,
        max_tokens=max_tokens or MAX_TOKENS,
    )
    content = safe_content(resp.choices[0].message.content, f"OpenRouter/{model}")
    if not content:
        raise _empty_content_error("OpenRouter", model, resp)
    return content


def call_nvidia(messages: Messages, task_type: str = "synthesis") -> str:
    """
    NVIDIA NIM call — Kimi K3.1 Pro for analytical roles
    (synthesis/summarize/research/deep_plan, switched from Nemotron
    2026-12-30), Kimi for general, Nemotron for other fallbacks.
    Applies role-specific temperature and token cap to prevent verbosity.
    TOOL_FORMAT_REMINDER injected only when task_type is a tool-calling role.
    """
    if not NVIDIA_API_KEY:
        raise LLMError("NVIDIA API key missing")

    system_text, user_messages = extract_system_messages(messages)

    # Inject tool format reminder only if this role needs tool calls
    TOOL_CALLING_ROLES = {"research"}   # extend if needed
    if task_type in TOOL_CALLING_ROLES:
        system_text = system_text + "\n" + TOOL_FORMAT_REMINDER

    # Synthesis is a one-line nightly verdict: 90s is enough for Kimi
    # and a timeout must reach the Gemini fallback fast (31 Dec 2026:
    # 150s x SDK retries ate the whole nightly window). Research and
    # deep_plan keep 150s - they read documents, not one-liners.
    timeout = 150 if task_type in {"research", "deep_plan"} else 90

    client = OpenAI(
        base_url="https://integrate.api.nvidia.com/v1",
        api_key=NVIDIA_API_KEY,
        timeout=timeout,
        max_retries=0,
    )
    if task_type in NVIDIA_ROLES:
        model = NVIDIA_ANALYTICAL_MODEL
    elif task_type == "general":
        model = NVIDIA_CHAT_MODEL
    else:
        model = NVIDIA_MODEL
    resp = client.chat.completions.create(
        model=model,
        messages=[{"role": "system", "content": system_text}] + user_messages,
        max_tokens=NVIDIA_MAX_TOKENS.get(task_type, MAX_TOKENS),
        temperature=NVIDIA_TEMPS.get(task_type, 0.7),
    )
    content = safe_content(resp.choices[0].message.content, "NVIDIA")
    if not content:
        raise _empty_content_error("NVIDIA", model, resp)
    return content


# ── Backward-compat wrappers ─────────────────────────────────────────────────

def call_openrouter(messages: Messages, strong: bool = False) -> str:
    """Legacy wrapper — maps strong=True/False to the new model-string API."""
    model = OPENROUTER_MODEL_AGENTIC if strong else OPENROUTER_MODEL_CHECKER
    return call_openrouter_model(messages, model)


# ── Test mode override ────────────────────────────────────────────────────────

def _apply_test_mode(task_type: str, provider_override: Optional[str]) -> Tuple[str, Optional[str]]:
    """
    In TEST_MODE, force all calls to the free checker model.
    Ignores any provider override — zero Claude spend during development.
    Exempts NVIDIA roles because they are already free.
    """
    if TEST_MODE and task_type not in NVIDIA_ROLES:
        logger.debug(f"TEST_MODE active: rerouting task_type='{task_type}' → 'checker' (free tier)")
        return "checker", None
    return task_type, provider_override


# ── Main router ───────────────────────────────────────────────────────────────

def route_llm(
    messages: Messages,
    task_type: str = "general",
    provider_override: Optional[str] = None,
    channel: str = "web",
) -> Tuple[str, str]:
    """
    Routes to the right model based on task_type.

    Task type → Model mapping (see config.py TASK_MODEL_MAP):
      general   → runner lanes (GLM primary, Kimi fallback, tool-calling)
      executor  → MiniMax M2.5            (background, 100% JSON compliance)
      planner   → Gemini 2.5 Flash-Lite   (background, decomposition)
      checker   → Nemotron Lightning free (classification, near-zero cost)
      synthesis → NVIDIA Kimi K3.1 Pro, fallback Gemini 2.5 Flash-Lite
                  (diverse provider/model, not the GLM chat model)
      summarize → NVIDIA Kimi K3.1 Pro, same diverse fallback

    Claude is kept only as:
      - manual override via provider_override="Claude"
      - last-resort fallback when all other providers fail
    """
    task_type, provider_override = _apply_test_mode(task_type, provider_override)
    task_type = task_type.lower()

    def do_route() -> Tuple[str, str]:
        scoped = _scope_messages(messages, task_type)

        # ── Manual provider override (UI selector or explicit call) ──────────
        if provider_override and provider_override not in (None, "Auto Default"):
            if provider_override == "Claude" and CLAUDE_API_KEY:
                try:
                    return call_claude(scoped), "Claude"
                except Exception as e:
                    logger.warning(f"Claude manual override failed: {e}")
            elif provider_override == "OpenRouter" and OPENROUTER_API_KEY:
                try:
                    return (call_openrouter_model(scoped, OPENROUTER_MODEL_AGENTIC),
                        f"OpenRouter/{OPENROUTER_MODEL_AGENTIC}")
                except Exception as e:
                    logger.warning(f"OpenRouter manual override failed: {e}")
            elif provider_override == "NVIDIA" and NVIDIA_API_KEY:
                try:
                    return call_nvidia(scoped, task_type=task_type), "NVIDIA"
                except Exception as e:
                    logger.warning(f"NVIDIA manual override failed: {e}")
            return f"Override '{provider_override}' failed or key missing.", "Error"

        # ── NVIDIA lane: text-only synthesis and summarization ────────────────
        if task_type in NVIDIA_ROLES:
            if NVIDIA_API_KEY:
                try:
                    return call_nvidia(scoped, task_type=task_type), "NVIDIA-Kimi"
                except Exception as e:
                    logger.warning(
                        f"NVIDIA {task_type} failed, falling back to "
                        f"OpenRouter/{OPENROUTER_MODEL_PLANNER}: {e}")
            # Diverse fallback: Gemini 2.5 Flash-Lite, NOT the GLM chat
            # model. 30 Dec 2026 both NVIDIA and GLM returned empty and
            # the log mislabelled GLM as "Gemini Flash" — a fallback that
            # shares the failing lane's model family is not a fallback.
            if OPENROUTER_API_KEY:
                try:
                    return (call_openrouter_model(scoped, OPENROUTER_MODEL_PLANNER),
                            f"OpenRouter/{OPENROUTER_MODEL_PLANNER}")
                except Exception as e:
                    logger.warning(
                        f"OpenRouter/{OPENROUTER_MODEL_PLANNER} NVIDIA "
                        f"fallback failed: {e}")
                # One retry with a smaller prompt: when a model returns
                # empty on a huge input, resending it unchanged proves
                # nothing. Shorter input, same diverse model.
                try:
                    logger.info(
                        f"Retrying {task_type} with shrunk prompt on "
                        f"OpenRouter/{OPENROUTER_MODEL_PLANNER}")
                    return (call_openrouter_model(
                                _shrink_messages(scoped),
                                OPENROUTER_MODEL_PLANNER, max_tokens=2048),
                            f"OpenRouter/{OPENROUTER_MODEL_PLANNER}-shrunk-retry")
                except Exception as e:
                    logger.warning(
                        f"OpenRouter/{OPENROUTER_MODEL_PLANNER} shrunk "
                        f"retry failed: {e}")

        # ── General chat: single runner path (GLM primary, Kimi
        # fallback, both with tools; guards + run log inside) ─────────
        if task_type == "general":
            from core.runner import run_conversation
            return run_conversation(scoped, channel=channel)

        # ── OpenRouter lane: all other task types ─────────────────────────────
        model = TASK_MODEL_MAP.get(task_type, OPENROUTER_MODEL_AGENTIC)
        if model and OPENROUTER_API_KEY:
            try:
                label = f"OpenRouter/{model.split('/')[-1]}"
                return call_openrouter_model(scoped, model), label
            except Exception as e:
                logger.warning(f"OpenRouter {model} failed for task_type={task_type}: {e}")

                # If primary OpenRouter model fails, try the agentic model as fallback
                if model != OPENROUTER_MODEL_AGENTIC:
                    try:
                        logger.info(f"Retrying with OpenRouter/{OPENROUTER_MODEL_AGENTIC} fallback for task_type={task_type}")
                        return (call_openrouter_model(scoped, OPENROUTER_MODEL_AGENTIC),
                                f"OpenRouter/{OPENROUTER_MODEL_AGENTIC}-fallback")
                    except Exception as e2:
                        logger.warning(f"OpenRouter/{OPENROUTER_MODEL_AGENTIC} fallback also failed: {e2}")

        # ── NVIDIA: free fallback for chat when OpenRouter models are down ───
        if task_type not in NVIDIA_ROLES and task_type != "general" and NVIDIA_API_KEY:
            try:
                logger.warning(f"OpenRouter failed for task_type={task_type} — falling back to NVIDIA")
                return call_nvidia(scoped, task_type=task_type), "NVIDIA-fallback"
            except Exception as e:
                logger.error(f"NVIDIA fallback also failed: {e}")

        # ── Claude: last resort — only when OpenRouter and NVIDIA are down ───
        if CLAUDE_API_KEY:
            try:
                logger.warning(f"All primary providers failed for task_type={task_type} — falling back to Claude")
                return call_claude(scoped), "Claude-fallback"
            except Exception as e:
                logger.error(f"Claude last-resort fallback also failed: {e}")

        return "All providers failed. Check API keys and logs.", "Error"

    # ── Execute and write audit trace ─────────────────────────────────────────
    t0 = time.perf_counter()
    response, provider = do_route()
    latency = time.perf_counter() - t0

    def _write_trace(lat_s: float):
        try:
            # Sanitise messages: strip system prompt, truncate long content
            def _sanitise_messages(msgs: Messages) -> list:
                out = []
                for m in msgs:
                    if m.get("role") == "system":
                        continue                       # never log the full 4k system prompt
                    content = m.get("content", "") or ""
                    out.append({
                        "role": m["role"],
                        "content": content[:400] + "…" if len(content) > 400 else content,
                    })
                return out

            record = {
                "ts":       datetime.now(timezone.utc),
                "task":     task_type,
                "provider": provider,
                "test":     TEST_MODE,
                "msgs":     _sanitise_messages(messages),
                "resp":     (response or "")[:800],    # cap response at 800 chars in log
                "lat":      lat_s,
            }

            with DbConn() as conn:
                with conn.cursor() as cur:
                    cur.execute("""
                        INSERT INTO llm_traces (ts, task_type, provider, test_mode, input_msgs, response, latency_s)
                        VALUES (%s, %s, %s, %s, %s, %s, %s)
                    """, (record["ts"], record["task"], record["provider"], 
                          record["test"], json.dumps(record["msgs"]), record["resp"], record["lat"]))
        except Exception as e:
            logger.warning(f"Trace write failed: {e}")

    # Fire-and-forget trace writing to avoid blocking the user
    threading.Thread(target=_write_trace, args=(latency,), daemon=True).start()

    return response, provider


# ── Streaming (WebSocket live output) ────────────────────────────────────────

def route_llm_stream(
    messages: Messages,
    provider_override: Optional[str] = None,
) -> Generator[Tuple[str, str], None, None]:
    """
    Streaming waterfall: OpenRouter agentic model → Claude.
    Yields (text_chunk, provider) tuples as the LLM produces tokens.
    Streaming is only used for the live agentic loop — always uses the
    agentic model (OPENROUTER_MODEL_AGENTIC), not the role-specific map.

    Usage:
        full_text = ""
        for chunk, provider in route_llm_stream(messages):
            full_text += chunk
            send_to_client(chunk)
    """
    _, provider_override = _apply_test_mode("general", provider_override)
    scoped = _scope_messages(messages, "general")
    system_text, user_messages = extract_system_messages(scoped)

    providers = (
        [provider_override]
        if provider_override and provider_override not in (None, "Auto Default")
        else ["OpenRouter", "Claude"]
    )

    for provider in providers:
        # ── OpenRouter streaming (agentic model) ───────────────────────────────
        if provider == "OpenRouter" and OPENROUTER_API_KEY:
            try:
                client = OpenAI(
                    base_url="https://openrouter.ai/api/v1",
                    api_key=OPENROUTER_API_KEY,
                    timeout=60,
                    max_retries=0,
                )
                resp = client.chat.completions.create(
                    model=OPENROUTER_MODEL_AGENTIC,
                    messages=[{"role": "system", "content": system_text}] + user_messages,
                    max_tokens=MAX_TOKENS,
                    stream=True,
                )
                for chunk in resp:
                    delta = chunk.choices[0].delta.content if chunk.choices else None
                    if delta:
                        yield delta, f"OpenRouter/{OPENROUTER_MODEL_AGENTIC}"
                return  # success — stop waterfall
            except Exception as e:
                logger.warning(f"OpenRouter stream failed: {e}")
                continue

        # ── Claude streaming (last resort) ────────────────────────────────────
        if provider == "Claude" and CLAUDE_API_KEY:
            try:
                client = anthropic.Anthropic(api_key=CLAUDE_API_KEY)
                with client.messages.stream(
                    model=CLAUDE_MODEL,
                    max_tokens=MAX_TOKENS,
                    system=[
                        {
                            "type": "text",
                            "text": system_text,
                            "cache_control": {"type": "ephemeral"},
                        }
                    ],
                    messages=user_messages,
                ) as stream:
                    for text in stream.text_stream:
                        yield text, "Claude"
                return
            except Exception as e:
                logger.warning(f"Claude stream failed: {e}")
                continue

    yield "All providers failed. Check API keys and logs.", "Error"
