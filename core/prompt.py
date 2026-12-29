"""
core/prompt.py — actions list and system-prompt assembly.

Moved verbatim from core/agent.py (split, 2026-12-17). Re-exported from
core.agent. build_system_prompt resolves build_actions_list and
get_session_summary in this module, so tests patch core.prompt.*.
Note: Path(__file__).parent.parent is still the project root, exactly as
when this code lived in core/agent.py.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import List

from core.config import SYSTEM_PROMPT
from core.memory import get_session_summary
from core.tool_dispatch import SKILLS_DIR

logger = logging.getLogger(__name__)


TOOLS_REGISTRY     = Path("tools_registry.json")

# ---------------------------------------------------------------------------
# Build actions list
# ---------------------------------------------------------------------------

def build_actions_list() -> str:
    lines: List[str] = []
    builtins = [
        ("web_search",         "Search web via Tavily. query"),
        ("browse",             "Browser navigate/read ONLY. Use THIS to research a page. args: url, action (navigate/read), target (selector for read). Do not click, type, or submit forms."),
        ("scrape_url",         "Scrape page content. url"),
        ("run_skill",          "Run a specialized Python Skill. skill_name, input_data"),
        ("updatecorememory",   "Write fact to memory. namespace, key, value, confidence, source"),
        ("listcorememory",     "Read all memory by namespace"),
        ("deletecorememory",   "Delete memory fact. namespace, key"),
    ]
    for name, desc in builtins:
        lines.append(f"- {name}: {desc}")

    if TOOLS_REGISTRY.exists():
        try:
            registry = json.loads(TOOLS_REGISTRY.read_text(encoding="utf-8"))
            for skill in registry.get("registered_skills", []):
                name  = skill.get("name", "unknown")
                short = skill.get("description", "no description").replace("\n", " ").strip()
                short = (short[:100] + "…") if len(short) > 100 else short
                lines.append(f"- run_skill('{name}'): {short}")
        except Exception as e:
            logger.warning("Could not read tools_registry.json: %s", e)

    if SKILLS_DIR.exists():
        registered: set = set()
        if TOOLS_REGISTRY.exists():
            try:
                reg        = json.loads(TOOLS_REGISTRY.read_text(encoding="utf-8"))
                registered = {s.get("name") for s in reg.get("registered_skills", [])}
            except Exception:
                pass
        for f in sorted(SKILLS_DIR.glob("*.py")):
            name = f.stem.removeprefix("tools_")
            if name not in registered:
                first = f.read_text(encoding="utf-8").split("\n")[0].strip(" #\"'")
                lines.append(f"- run_skill('{name}') [unregistered]: {first or 'no description'}")

    return "\n".join(lines) if lines else "No skills registered yet."


# ---------------------------------------------------------------------------
# System prompt assembly
# ---------------------------------------------------------------------------

def build_system_prompt(session_id: str, current_query: str = "", memory_types: list[str] = None) -> str:
    from core.memory import format_core_memory_for_prompt, format_memory_by_namespace
    # Selective retrieval: only top facts relevant to the current query
    user_mem = format_core_memory_for_prompt(current_query, memory_types=memory_types)
    
    # Read ONLY task facts into task_memory slot (keep full for now as they are short-lived)
    task_mem = format_memory_by_namespace(["task"])

    # Corrections journal + own notes are standing rules: inject them into
    # every system prompt, like AGENTS.md. Stored but not injected, they
    # would only surface if the model happened to call a tool.
    rules_mem = format_memory_by_namespace(["corrections", "notes"])
    # Session continuity: last tasks from the DB on every turn, so after
    # sleep/restart the agent restores context instead of claiming it
    # does not see the previous session (29 Dec 2026).
    from core.session_continuity import build_continuity_block
    continuity = build_continuity_block(session_id)
    try:
        from core.db import get_core_memory as _gcm
        _skills = _gcm("skills")
        if _skills:
            rules_mem += "\n\nМої скіли (читай потрібний через read_skill перед задачею): " + ", ".join(r["key"] for r in _skills)
    except Exception:
        pass

    # NOTE: "research" is explicitly excluded from the system prompt!

    # Lever 2C: cap session summary to ~100 tokens
    summary = get_session_summary(session_id) or ""
    if summary and len(summary) > 400:
        summary = summary[:400] + "\u2026"
    
    soul = ""
    try:
        from pathlib import Path as _P
        root = _P(__file__).resolve().parent.parent
        soul = (root / "SOUL.md").read_text(encoding="utf-8")
        arch = root / "AGENTS.md"
        for extra in ("AGENTS.md", "USER.md", "HEARTBEAT.md"):
            f = root / extra
            if f.exists():
                soul += "\n\n" + f.read_text(encoding="utf-8")
    except OSError:
        pass
    return (soul + "\n\n" if soul else "") + \
        (("## Журнал поправок і мої нотатки\n" + rules_mem + "\n\n")
         if rules_mem else "") + \
        ((continuity + "\n\n") if continuity else "") + SYSTEM_PROMPT.format(
        actions_list    = build_actions_list(),
        user_memory     = user_mem or "",           # Lever 2B: empty string, not label
        task_memory     = task_mem or "",            # Lever 2B: empty string, not label
        session_summary = summary,
    )
