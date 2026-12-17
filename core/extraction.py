"""
core/extraction.py — core-fact extraction pre-screen and background writer.

Moved verbatim from core/agent.py (split, 2026-12-17). Re-exported from
core.agent, so process_user_message and tests keep resolving
safe_extract_core_facts via core.agent globals.
"""

from __future__ import annotations

import json
import logging
import re

from core.llm import route_llm
from core.memory import extract_core_facts

logger = logging.getLogger(__name__)


# ── Extraction pre-screen ─────────────────────────────────────────────────────

SKIP_EXTRACTION_PATTERNS = [
    r"^(ok|okay|thanks|thank you|got it|sure|sounds good|great)[.!]?$",
    r"^(yes|no|maybe|correct|right|exactly)[.!]?$",
    r"^(can you )?(rephrase|clarify|explain that again)[.?]?$",
    r"^(go ahead|proceed|continue|next)[.!]?$",
    r"^[\U00010000-\U0010ffff\U00002600-\U000027ff]+$",  # emoji-only
]

# Turns containing these signals are ALWAYS extracted regardless of length.
# These are the highest-value facts in the system — never skip them.
IDENTITY_SIGNALS = [
    r"\bmy name is\b", r"\bi('m| am)\b", r"\bcall me\b",
    r"\bwe are\b",     r"\bour company\b", r"\bi run\b",
    r"\bi own\b",      r"\bmy business\b", r"\bmy budget\b",
    r"\bmy goal\b",    r"\bmy email\b",    r"\bmy phone\b",
]

# Turns containing these signals likely produce task: or research: facts.
# Always extract — they carry structured business content worth storing.
RICH_CONTENT_SIGNALS = [
    r"\bfind\b",     r"\bresearch\b", r"\banalyze\b", r"\banalyse\b",
    r"\bbudget\b",   r"\bdeadline\b", r"\bschedule\b", r"\bcompany\b",
    r"\bcontact\b",  r"\bemail\b",    r"\blead\b",     r"\bproject\b",
]

# Short structured data — zip codes, dollar amounts, dates, durations.
# These bypass the length gate because they are high-value despite being brief.
STRUCTURED_DATA_SIGNALS = [
    r"\b\d{4,5}\b",                                # zip codes, years, budgets
    r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\w*\s+\d{1,2}\b",  # dates
    r"\$[\d,]+",                                    # dollar amounts
    r"\b\d+\s*(?:days?|weeks?|months?)\b",          # durations
    r"\b[A-Z]{1,2}\d{1,2}\s?\d[A-Z]{2}\b",         # UK postcodes
]

def should_extract(prompt: str, answer: str) -> bool:
    """
    Returns True if this turn is worth sending to the extraction LLM.

    Decision order:
      1. Identity signal in prompt  → always True  (user: namespace facts)
      2. Rich content signal        → always True  (task:/research: facts)
      3. Structured data signal     → always True  (dates, money, codes)
      4. Combined length < 40 chars → False        (trivially short exchange)
      5. Pure acknowledgment prompt → False        (ok / yes / thanks / etc.)
      6. Default                    → True
    """
    # Priority 1 — identity override: short but high value, never skip
    if any(re.search(s, prompt, re.IGNORECASE) for s in IDENTITY_SIGNALS):
        return True

    # Priority 2 — rich content: research/task facts, never skip
    if any(re.search(s, prompt, re.IGNORECASE) for s in RICH_CONTENT_SIGNALS):
        return True

    # Priority 3 — structured data: dates, money, zip codes — short but valuable
    if any(re.search(s, prompt) for s in STRUCTURED_DATA_SIGNALS):
        return True

    # Gate 1 — combined length: too short to contain anything memorable
    if len((prompt + " " + answer).strip()) < 40:
        logger.debug(f"Extraction skipped (short exchange): '{prompt[:60]}'")
        return False

    # Gate 2 — pure acknowledgment pattern
    for pattern in SKIP_EXTRACTION_PATTERNS:
        if re.match(pattern, prompt.strip(), re.IGNORECASE):
            logger.debug(f"Extraction skipped (ack pattern): '{prompt[:60]}'")
            return False

    return True

def safe_extract_core_facts(prompt: str, answer: str, session_id: str,
                             from_skill_success: bool = False):
    """
    Background thread: extract facts from a turn and write to corememory.
    Pre-screens the turn before making any LLM call.
    All writes pass through the confidence gate in update_core_memory().
    """
    # Gate 1 — only extract from user identity OR confirmed skill success
    is_user_identity = any(
        re.search(s, prompt, re.IGNORECASE) for s in IDENTITY_SIGNALS
    )
    if not is_user_identity and not from_skill_success:
        return

    # Gate 2 — never extract if response contains failure language
    POISON_SIGNALS = [
        "cannot", "unable", "can't", "limitation", "incapable",
        "failed", "error", "blocked", "timeout", "captcha",
        "cannot display", "cannot solve", "cannot show"
    ]
    if any(s in answer.lower() for s in POISON_SIGNALS) and not is_user_identity:
        return

    # ── NEW: pre-check — free exit before any LLM cost ───────────────────────
    if not should_extract(prompt, answer):
        return
    # ─────────────────────────────────────────────────────────────────────────

    try:
        from core.db import upsert_memory_with_embedding, NS_USER
        raw = extract_core_facts(prompt, answer, route_llm)
        if not raw or not raw.strip():
            return

        written, skipped = 0, 0
        for line in raw.strip().splitlines():
            line = line.strip()
            if not line or not line.startswith("{"):
                continue
            try:
                fact = json.loads(line)

                # ── SHIELD: NEVER extract 'Agent Limitations' or 'Incapabilities' ──
                # This prevents the 'I cannot' loop where the agent teaches itself it is incompetent.
                if fact.get("namespace") == "agent":
                    val = str(fact.get("value", "")).lower()
                    if any(s in val for s in ["cannot", "unable", "limitation", "incapable", "don't have", "do not have"]):
                        logger.debug(f"Shielded agent limitation fact: {fact['key']}='{val}'")
                        continue
                # ───────────────────────────────────────────────────────────────────

                ns        = fact.get("namespace", "task")
                key       = fact.get("key", "").strip()
                val       = fact.get("value", "").strip()
                source    = fact.get("source", "agent_inferred")
                conf      = float(fact.get("confidence", 0.5))
                expires_days = fact.get("expires_days")

                # 3c. Add default TTL for extracted facts (low-confidence)
                if expires_days is None and conf < 0.95:
                    expires_days = 7  # auto-extracted facts expire in 7 days

                if key and val:
                    success = upsert_memory_with_embedding(
                        namespace=ns, key=key, value=val,
                        source=source, confidence=conf,
                        session_id=session_id,
                        expires_days=int(expires_days) if expires_days else None
                    )
                    if success:
                        written += 1
                    else:
                        skipped += 1
            except (json.JSONDecodeError, KeyError, ValueError) as e:
                logger.debug(f"Skipping malformed memory fact: {e} — {line[:80]}")
                skipped += 1

        logger.debug(f"Memory extraction: {written} written, {skipped} skipped/blocked")

    except Exception as e:
        logger.debug(f"Background core-fact extraction failed: {e}")
