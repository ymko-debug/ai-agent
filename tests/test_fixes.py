"""
tests/test_fixes.py
===================
Validates all 4 fixes applied after the April 5 audit.
Run with:  pytest tests/test_fixes.py -v

Sections:
  RC1 — NIM timeout raised for deep planner
  RC2 — Role-specific system prompt scoping
  RC3 — Plan framing + _PLAN_POISON discard guard
  RC4 — ensure_embedding_column idempotent migration

Tests are split into:
  - Unit tests (no API calls, fully mocked)
  - Canary smoke tests (live API, cheap/free endpoints only)
"""

import re
import sys
import json
import time
import pytest
import concurrent.futures
from unittest.mock import patch, MagicMock, call
from typing import List, Dict, Optional, Tuple

# ─── Canary toggle ────────────────────────────────────────────────────────────
# Set CANARY=False to skip live API calls entirely (CI-safe mode)
CANARY = True   # flip to False in CI without NVIDIA/OpenRouter keys

# ─── Helpers ──────────────────────────────────────────────────────────────────

def _make_messages(content="hello"):
    return [{"role": "user", "content": content}]

def _make_system_messages(system_text, content="hello"):
    return [{"role": "system", "content": system_text}, {"role": "user", "content": content}]


# ══════════════════════════════════════════════════════════════════════════════
# RC1 — NIM timeout raised (plan_timeout logic)
# ══════════════════════════════════════════════════════════════════════════════

class TestRC1_PlannerTimeout:
    """
    Verifies the plan_timeout variable is correctly derived from prompt complexity
    and that the futures.wait() call respects it.
    """

    def test_complex_task_gets_25s_timeout(self):
        """Prompt containing a COMPLEX_SIGNAL must yield plan_timeout=25.0."""
        from core.agent import _is_complex_task
        complex_prompts = [
            "research competitors in my industry",
            "find all email addresses on this site",
            "analyse the top 5 SaaS pricing pages",
            "register me on Etsy",
        ]
        for prompt in complex_prompts:
            assert _is_complex_task(prompt), f"Expected complex: {prompt!r}"

    def test_simple_task_gets_10s_timeout(self):
        """Short conversational prompts must NOT be flagged as complex."""
        from core.agent import _is_complex_task
        simple_prompts = [
            "what time is it?",
            "hello",
            "write me a haiku",
            "what is 2+2",
        ]
        for prompt in simple_prompts:
            assert not _is_complex_task(prompt), f"Expected simple: {prompt!r}"

    def test_plan_timeout_value_in_process_user_message(self):
        """
        Spy on concurrent.futures.wait to confirm it receives the right timeout.
        We mock _run_planner and all I/O, then inspect the futures.wait call.
        """
        import core.agent as agent_mod
        captured_timeouts = []

        original_wait = concurrent.futures.wait
        def spy_wait(fs, timeout=None):
            captured_timeouts.append(timeout)
            # Return immediately so the test doesn't hang
            done = set(fs)
            return done, set()

        mock_result = {"answer": "ok", "provider": "Mock", "search_label": "test"}

        with patch("concurrent.futures.wait", side_effect=spy_wait), \
             patch.object(agent_mod, "_run_planner", return_value="1. step"), \
             patch.object(agent_mod, "agentic_loop", return_value=("ok", "Mock")), \
             patch.object(agent_mod, "build_system_prompt", return_value="sys"), \
             patch.object(agent_mod, "build_actions_list", return_value=""), \
             patch.object(agent_mod, "is_over_daily_limit", return_value=False), \
             patch.object(agent_mod, "log_call"), \
             patch.object(agent_mod, "load_history", return_value=[]), \
             patch.object(agent_mod, "maybe_summarize_session"), \
             patch.object(agent_mod, "safe_extract_core_facts"):

            agent_mod.process_user_message(
                prompt="research competitors in depth",
                session_id="test_rc1_complex",
            )

        # The plan future wait should be 25.0 for complex tasks
        plan_timeouts = [t for t in captured_timeouts if t in (10.0, 25.0)]
        assert 25.0 in plan_timeouts, (
            f"Expected plan_timeout=25.0 for complex task, got timeouts: {captured_timeouts}"
        )

    def test_simple_task_plan_timeout(self):
        """Simple task should use 10.0s timeout."""
        import core.agent as agent_mod
        captured_timeouts = []

        def spy_wait(fs, timeout=None):
            captured_timeouts.append(timeout)
            return set(fs), set()

        with patch("concurrent.futures.wait", side_effect=spy_wait), \
             patch.object(agent_mod, "_run_planner", return_value=""), \
             patch.object(agent_mod, "agentic_loop", return_value=("ok", "Mock")), \
             patch.object(agent_mod, "build_system_prompt", return_value="sys"), \
             patch.object(agent_mod, "build_actions_list", return_value=""), \
             patch.object(agent_mod, "is_over_daily_limit", return_value=False), \
             patch.object(agent_mod, "log_call"), \
             patch.object(agent_mod, "load_history", return_value=[]), \
             patch.object(agent_mod, "maybe_summarize_session"), \
             patch.object(agent_mod, "safe_extract_core_facts"):

            agent_mod.process_user_message(
                prompt="hello world",
                session_id="test_rc1_simple",
            )

        plan_timeouts = [t for t in captured_timeouts if t in (10.0, 25.0)]
        assert 10.0 in plan_timeouts, (
            f"Expected plan_timeout=10.0 for simple task, got: {captured_timeouts}"
        )


# ══════════════════════════════════════════════════════════════════════════════
# RC2 — Role-specific system prompt scoping
# ══════════════════════════════════════════════════════════════════════════════

class TestRC2_ScopeMessages:
    """
    Core fix: _scope_messages() must replace the system prompt for
    non-agentic roles and leave it untouched for agentic roles.
    """

    def setup_method(self):
        from core.llm import _scope_messages, ROLE_SYSTEM_PROMPTS
        self._scope = _scope_messages
        self._role_prompts = ROLE_SYSTEM_PROMPTS

    def _get_system(self, messages):
        for m in messages:
            if m["role"] == "system":
                return m["content"]
        return None

    # ── Roles that MUST get scoped prompts ────────────────────────────────────

    @pytest.mark.parametrize("role", ["checker", "planner", "deep_plan", "synthesis", "summarize", "executor"])
    def test_non_agent_roles_get_minimal_prompt(self, role):
        """Each non-agentic role must receive only its role-specific prompt."""
        big_system = "A" * 4000   # simulate the full 4k SYSTEM_PROMPT
        msgs = _make_system_messages(big_system, content="ping")
        scoped = self._scope(msgs, role)
        sys_text = self._get_system(scoped)
        assert sys_text is not None
        assert sys_text != big_system, f"Role {role!r} still gets full SYSTEM_PROMPT"
        assert sys_text == self._role_prompts[role], f"Role {role!r} got unexpected prompt"
        assert len(sys_text) < 400, f"Role {role!r} prompt too large: {len(sys_text)} chars"

    @pytest.mark.parametrize("role", ["checker", "planner", "deep_plan", "synthesis", "summarize"])
    def test_non_agent_roles_strip_full_prompt_no_system_msg(self, role):
        """If no system message is present, non-agent roles still get scoped prompt."""
        msgs = _make_messages("ping")
        scoped = self._scope(msgs, role)
        sys_text = self._get_system(scoped)
        assert sys_text == self._role_prompts[role]

    # ── Roles that MUST NOT be scoped ─────────────────────────────────────────

    @pytest.mark.parametrize("role", ["general", "critical", "fallback", "unknown_role"])
    def test_agentic_roles_keep_full_prompt(self, role):
        """Agentic roles must pass messages through unchanged."""
        big_system = "A" * 4000
        msgs = _make_system_messages(big_system, content="do something")
        scoped = self._scope(msgs, role)
        assert scoped is msgs, f"Role {role!r} should return messages unmodified"

    # ── Checker must never produce toolcalls ──────────────────────────────────

    def test_checker_prompt_explicitly_forbids_toolcalls(self):
        checker_prompt = self._role_prompts["checker"]
        assert "toolcall" in checker_prompt.lower() or "<toolcall>" in checker_prompt, (
            "Checker prompt must explicitly mention toolcall to prevent GLM from generating them"
        )
        # Must say "Never" before the word toolcall
        idx_never = checker_prompt.lower().find("never")
        idx_toolcall = checker_prompt.lower().find("toolcall")
        assert idx_never < idx_toolcall, (
            "Checker prompt must say 'Never' BEFORE 'toolcall'"
        )

    # ── Planner must refuse to ask for clarification ──────────────────────────

    def test_planner_prompt_forbids_clarification_requests(self):
        planner_prompt = self._role_prompts["planner"]
        assert "Do NOT ask for clarification" in planner_prompt, (
            "Planner prompt must explicitly forbid clarification requests"
        )
        assert "Do NOT say" in planner_prompt or "never say" in planner_prompt.lower(), (
            "Planner prompt must tell the model not to say 'I need more info'"
        )

    # ── User messages are preserved after scoping ─────────────────────────────

    def test_user_messages_preserved_after_scoping(self):
        msgs = [
            {"role": "system", "content": "big prompt"},
            {"role": "user", "content": "What is 2+2?"},
            {"role": "assistant", "content": "4"},
            {"role": "user", "content": "Are you sure?"},
        ]
        scoped = self._scope(msgs, "checker")
        non_sys = [m for m in scoped if m["role"] != "system"]
        orig_non_sys = [m for m in msgs if m["role"] != "system"]
        assert non_sys == orig_non_sys, "User/assistant messages must survive scoping"


# ══════════════════════════════════════════════════════════════════════════════
# RC3 — Plan framing + PLAN_POISON guard
# ══════════════════════════════════════════════════════════════════════════════

class TestRC3_PlannerOutput:
    """
    Validates two sub-fixes:
    1. _PLAN_POISON causes bad plan outputs to be discarded (return "")
    2. plan_context is prepended to the user content, not appended
    """

    def test_plan_poison_discards_clarification_response(self):
        """Plans that ask the user for clarification must be silently discarded."""
        from core.agent import _run_fast_planner

        poison_responses = [
            "I need more information about what you mean by this task.",
            "Please tell me what the goal is before I can plan.",
            "Could you please clarify the scope of this work?",
            "What would you like me to do exactly?",
            "Could you clarify — is this about X or Y?",
        ]

        for poison in poison_responses:
            with patch("core.agent.route_llm", return_value=(poison, "mock")):
                result = _run_fast_planner("do something", "- web_search")
            assert result == "", (
                f"Expected empty string for poison plan, got: {result!r}"
            )

    def test_plan_poison_allows_good_plan(self):
        """A proper numbered plan must pass through unchanged."""
        from core.agent import _run_fast_planner
        good_plan = (
            "1. Use web_search to find relevant pages.\n"
            "2. Use browse to navigate to the top result.\n"
            "3. Use run_skill to extract data."
        )
        with patch("core.agent.route_llm", return_value=(good_plan, "mock")):
            result = _run_fast_planner("research X", "- web_search")
        assert result == good_plan, "Good plan must pass through unchanged"

    def test_plan_is_prepended_not_appended(self):
        """
        When a plan exists, the user_content must START with [Task plan]
        and the USER REQUEST section must come AFTER it.
        """
        import core.agent as agent_mod
        captured_messages = []

        def capture_loop(messages, system_prompt, provider_override, session_id,
                         original_prompt="", is_complex=False):
            captured_messages.extend(messages)
            return ("answer", "Mock")

        with patch.object(agent_mod, "agentic_loop", side_effect=capture_loop), \
             patch.object(agent_mod, "_run_planner",
                          return_value="1. web_search\n2. browse"), \
             patch.object(agent_mod, "build_system_prompt", return_value="sys"), \
             patch.object(agent_mod, "build_actions_list", return_value=""), \
             patch.object(agent_mod, "is_over_daily_limit", return_value=False), \
             patch.object(agent_mod, "log_call"), \
             patch.object(agent_mod, "load_history", return_value=[]), \
             patch.object(agent_mod, "maybe_summarize_session"), \
             patch.object(agent_mod, "safe_extract_core_facts"), \
             patch("concurrent.futures.wait",
                   side_effect=lambda fs, timeout=None: (set(fs), set())):

            agent_mod.process_user_message(
                prompt="research competitors",
                session_id="test_rc3_plan_prepend",
            )

        user_msgs = [m for m in captured_messages if m.get("role") == "user"]
        assert user_msgs, "No user message found in captured agentic_loop call"
        last_user_content = user_msgs[-1]["content"]

        # Plan must appear BEFORE the original prompt
        plan_idx = last_user_content.find("Task plan")
        request_idx = last_user_content.find("USER REQUEST")
        assert plan_idx != -1, "plan_context not found in user message"
        assert request_idx != -1, "USER REQUEST not found in user message"
        assert plan_idx < request_idx, (
            f"Plan must appear before USER REQUEST. "
            f"plan_idx={plan_idx}, request_idx={request_idx}"
        )

    def test_no_plan_keeps_original_prompt_unchanged(self):
        """When _run_planner returns empty, the message must just be the original prompt."""
        import core.agent as agent_mod
        captured_messages = []

        def capture_loop(messages, system_prompt, provider_override, session_id,
                         original_prompt="", is_complex=False):
            captured_messages.extend(messages)
            return ("answer", "Mock")

        with patch.object(agent_mod, "agentic_loop", side_effect=capture_loop), \
             patch.object(agent_mod, "_run_planner", return_value=""), \
             patch.object(agent_mod, "build_system_prompt", return_value="sys"), \
             patch.object(agent_mod, "build_actions_list", return_value=""), \
             patch.object(agent_mod, "is_over_daily_limit", return_value=False), \
             patch.object(agent_mod, "log_call"), \
             patch.object(agent_mod, "load_history", return_value=[]), \
             patch.object(agent_mod, "maybe_summarize_session"), \
             patch.object(agent_mod, "safe_extract_core_facts"), \
             patch("concurrent.futures.wait",
                   side_effect=lambda fs, timeout=None: (set(fs), set())):

            agent_mod.process_user_message(
                prompt="hello world",
                session_id="test_rc3_no_plan",
            )

        user_msgs = [m for m in captured_messages if m.get("role") == "user"]
        last_content = user_msgs[-1]["content"]
        assert "Task plan" not in last_content, "No plan should appear when planner returns empty"
        assert "hello world" in last_content


# ══════════════════════════════════════════════════════════════════════════════
# RC4 — ensure_embedding_column migration
# ══════════════════════════════════════════════════════════════════════════════

class TestRC4_EmbeddingColumnMigration:
    """
    Verifies ensure_embedding_column() is idempotent, runs in a fresh
    connection, and correctly detects both present/absent states.
    """

    def test_runs_alter_when_column_missing(self):
        """If the column doesn't exist, ALTER TABLE must be executed."""
        from core.db import ensure_embedding_column

        mock_conn = MagicMock()
        mock_cur = MagicMock()
        mock_conn.__enter__ = MagicMock(return_value=mock_conn)
        mock_conn.__exit__ = MagicMock(return_value=False)
        mock_cur.__enter__ = MagicMock(return_value=mock_cur)
        mock_cur.__exit__ = MagicMock(return_value=False)
        mock_conn.cursor.return_value = mock_cur
        mock_cur.fetchone.return_value = (0,)   # column does NOT exist

        with patch("core.db.DbConn", return_value=mock_conn):
            result = ensure_embedding_column()

        alter_calls = [
            str(c) for c in mock_cur.execute.call_args_list
            if "ALTER TABLE" in str(c)
        ]
        assert len(alter_calls) > 0, "ALTER TABLE must be called when column is missing"
        assert result is True

    def test_skips_alter_when_column_exists(self):
        """If the column already exists, no ALTER TABLE should be executed."""
        from core.db import ensure_embedding_column

        mock_conn = MagicMock()
        mock_cur = MagicMock()
        mock_conn.__enter__ = MagicMock(return_value=mock_conn)
        mock_conn.__exit__ = MagicMock(return_value=False)
        mock_cur.__enter__ = MagicMock(return_value=mock_cur)
        mock_cur.__exit__ = MagicMock(return_value=False)
        mock_conn.cursor.return_value = mock_cur
        mock_cur.fetchone.return_value = (1,)   # column EXISTS

        with patch("core.db.DbConn", return_value=mock_conn):
            result = ensure_embedding_column()

        alter_calls = [
            str(c) for c in mock_cur.execute.call_args_list
            if "ALTER TABLE" in str(c)
        ]
        assert len(alter_calls) == 0, "ALTER TABLE must NOT be called when column already exists"
        assert result is False

    def test_is_called_from_startup(self):
        """main.py startup event must call ensure_embedding_column after initdb."""
        import ast, pathlib
        src = pathlib.Path("main.py").read_text(encoding="utf-8")
        # Check both functions appear in startup handler
        assert "ensure_embedding_column" in src, (
            "main.py must import and call ensure_embedding_column()"
        )
        # ensure_embedding_column must appear AFTER initdb in the source
        idx_init = src.find("initdb")
        idx_mig  = src.find("ensure_embedding_column")
        assert idx_init != -1, "initdb() missing from main.py startup"
        assert idx_mig != -1, "ensure_embedding_column() missing from main.py startup"
        assert idx_init < idx_mig, \
            "ensure_embedding_column() must be called AFTER initdb() in startup"

    def test_exception_returns_false_not_raises(self):
        """DB errors must be logged, not propagated — never crash startup."""
        from core.db import ensure_embedding_column

        mock_conn = MagicMock()
        mock_conn.__enter__ = MagicMock(side_effect=Exception("DB is down"))
        mock_conn.__exit__ = MagicMock(return_value=False)

        with patch("core.db.DbConn", return_value=mock_conn):
            result = ensure_embedding_column()

        assert result is False, "ensure_embedding_column must return False on error, not raise"


# ══════════════════════════════════════════════════════════════════════════════
# CANARY SMOKE TESTS — live API, cheap/free only
# ══════════════════════════════════════════════════════════════════════════════

@pytest.mark.skipif(not CANARY, reason="CANARY=False — skipping live API tests")
class TestCanary:
    """
    Live smoke tests against real providers.
    Each test validates end-to-end that the fixes hold under actual API calls.
    Uses only FREE endpoints (GLM checker, NVIDIA, Flash-Lite planner).
    """

    def test_canary_rc2_checker_no_toolcall(self):
        """
        GLM-4.5 checker must respond YES/NO to a yes/no question.
        Before RC2: returned <toolcall>{"tool": "ping"...} 
        After RC2:  returns YES or NO only.
        """
        from core.llm import route_llm
        response, provider = route_llm(
            [{"role": "user", "content": "Reply YES or NO: is 2+2=4?"}],
            task_type="checker",
        )
        assert "<toolcall>" not in response, (
            f"FAIL (RC2): Checker still produces toolcall. Response: {response!r}"
        )
        assert response.strip().upper() in ("YES", "YES.", "YES!"), (
            f"FAIL (RC2): Checker gave unexpected response: {response!r}"
        )
        print(f"\n  ✅ RC2 Checker [{provider}]: {response!r}")

    def test_canary_rc2_synthesis_no_chat(self):
        """
        Synthesis role must echo back 'SYNTHESIS_OK' literally.
        Before RC2: returned chatty 'I'm ready to help...' response.
        After RC2:  returns exactly 'SYNTHESIS_OK'.
        """
        from core.llm import route_llm
        response, provider = route_llm(
            [{"role": "user", "content": "Reply with exactly this word: SYNTHESIS_OK"}],
            task_type="synthesis",
        )
        chatty_patterns = [
            "i'm here", "i'm ready", "would you like", "how can i",
            "what would you", "i need more", "please tell"
        ]
        lower_resp = response.lower()
        for pat in chatty_patterns:
            assert pat not in lower_resp, (
                f"FAIL (RC2): Synthesis still gives chatty reply. Response: {response!r}"
            )
        assert "SYNTHESIS_OK" in response, (
            f"FAIL (RC2): Synthesis didn't return expected token. Response: {response!r}"
        )
        print(f"  ✅ RC2 Synthesis [{provider}]: {response!r}")

    def test_canary_rc2_planner_produces_numbered_steps(self):
        """
        Planner must return a numbered plan even for a vague prompt.
        Before RC2: returned 'I need more information...'
        After RC2:  returns '1. ... 2. ...'
        """
        from core.llm import route_llm
        response, provider = route_llm(
            [{"role": "user", "content": (
                "Plan how to complete: \"do something\"\n"
                "Available actions:\n- web_search\n- browse\n"
                "Write a numbered plan (max 5 steps). Do NOT execute — only plan."
            )}],
            task_type="planner",
        )
        clarification_patterns = [
            "i need more", "please tell me", "could you please",
            "what would you", "need more information"
        ]
        lower_resp = response.lower()
        for pat in clarification_patterns:
            assert pat not in lower_resp, (
                f"FAIL (RC2): Planner still asks for clarification. Response: {response!r}"
            )
        # Must have at least one numbered step
        assert re.search(r"^\s*1[\.\)\s]", response, re.MULTILINE), (
            f"FAIL (RC2): Planner didn't produce numbered steps. Response: {response!r}"
        )
        print(f"  ✅ RC2 Planner [{provider}]: first line: {response.splitlines()[0]!r}")

    def test_canary_rc1_nim_responds_before_timeout(self):
        """
        NVIDIA NIM must respond to a simple prompt within 25 seconds.
        Verifies cold-start performance under the new timeout budget.
        """
        from core.llm import call_nvidia
        start = time.time()
        response = call_nvidia(
            [{"role": "user", "content": "Reply with exactly: NIM_OK"}],
            task_type="synthesis",
        )
        elapsed = time.time() - start
        assert "NIM_OK" in response, f"NIM didn't echo back. Response: {response!r}"
        assert elapsed < 25.0, f"NIM took {elapsed:.1f}s — exceeds 25s budget"
        print(f"  ✅ RC1 NIM responded in {elapsed:.1f}s: {response!r}")

    def test_canary_rc3_deep_planner_returns_actionable_plan(self):
        """
        Deep planner must return a numbered plan with tool names, not prose.
        Tests the full stack: _run_deep_planner → route_llm (deep_plan) → NIM.
        """
        from core.agent import _run_deep_planner, build_actions_list

        actions = build_actions_list()
        plan = _run_deep_planner(
            prompt="find the top 3 competitors of Stripe",
            actions_list=actions,
            session_id="canary_rc3",
        )
        assert plan, "Deep planner returned empty string"
        has_step = re.search(r"^\s*1[\.\)\s]", plan, re.MULTILINE)
        assert has_step, f"Deep plan has no numbered steps: {plan!r}"
        has_tool = any(t in plan for t in ["web_search", "browse", "run_skill", "scrape_url"])
        assert has_tool, f"Deep plan references no known tools: {plan!r}"
        print(f"  ✅ RC3 Deep plan (first line): {plan.splitlines()[0]!r}")


# ══════════════════════════════════════════════════════════════════════════════
# TRACE REGRESSION — replay the exact failing scenarios from the audit log
# ══════════════════════════════════════════════════════════════════════════════

class TestAuditLogRegressions:
    """
    Exact replay of the 4 broken cases seen in llm-traces05.04.txt.
    These use mocking but reproduce the exact message payloads from the traces.
    """

    def test_regression_checker_ping_no_toolcall(self):
        """
        Trace: checker received 'ping' → returned <toolcall>{"tool":"ping"...}
        After fix: must NOT produce any toolcall.
        """
        from core.llm import _scope_messages, ROLE_SYSTEM_PROMPTS
        msgs = [{"role": "user", "content": "ping"}]
        scoped = _scope_messages(msgs, "checker")
        sys_content = next(m["content"] for m in scoped if m["role"] == "system")
        # The system prompt itself must forbid toolcalls
        assert "Never" in sys_content or "never" in sys_content
        assert "toolcall" in sys_content.lower()

    def test_regression_synthesis_fallback_ok(self):
        """
        Trace: synthesis received 'Reply: FALLBACK_OK' → returned chatty response.
        After fix: system prompt must not make model think it's the orchestrator.
        """
        from core.llm import _scope_messages, ROLE_SYSTEM_PROMPTS
        msgs = [{"role": "user", "content": "Reply: FALLBACK_OK"}]
        scoped = _scope_messages(msgs, "synthesis")
        sys_content = next(m["content"] for m in scoped if m["role"] == "system")
        # Must not contain agent-like language
        agent_tells = ["you are an autonomous", "tool-calling", "skill", "SYSTEM_PROMPT"]
        for tell in agent_tells:
            assert tell.lower() not in sys_content.lower(), (
                f"Synthesis system prompt still has agent language: {tell!r}"
            )

    def test_regression_planner_vague_task_no_ask(self):
        """
        Trace: planner got 'do something' → asked 'I need more information...'
        After fix: _PLAN_POISON must catch this if it still occurs.
        """
        from core.agent import _run_fast_planner
        bad_output = "I need more information to create a plan. Please tell me what \"do something\" entails."
        with patch("core.agent.route_llm", return_value=(bad_output, "mock")):
            result = _run_fast_planner("do something", "- web_search")
        assert result == "", (
            f"PLAN_POISON should have discarded the clarification response, got: {result!r}"
        )

    def test_regression_embedding_backfill_error_caught(self):
        """
        Trace: 'Embedding backfill failed for user:test_fix1_key: column "embedding" does not exist'
        After fix: ensure_embedding_column() must catch this and return False, not crash.
        """
        from core.db import ensure_embedding_column

        mock_conn = MagicMock()
        mock_cur = MagicMock()
        mock_conn.__enter__ = MagicMock(return_value=mock_conn)
        mock_conn.__exit__ = MagicMock(return_value=False)
        mock_cur.__enter__ = MagicMock(return_value=mock_cur)
        mock_cur.__exit__ = MagicMock(return_value=False)
        mock_conn.cursor.return_value = mock_cur
        # Simulate psycopg2 error: column does not exist
        mock_cur.fetchone.side_effect = Exception(
            'column "embedding" of relation "corememory" does not exist'
        )

        with patch("core.db.DbConn", return_value=mock_conn):
            try:
                result = ensure_embedding_column()
                assert result is False
            except Exception as e:
                pytest.fail(
                    f"ensure_embedding_column raised instead of returning False: {e}"
                )


class TestRC2_StreamNotBypassed:
    """
    Verifies route_llm_stream uses the scoped message path,
    not the raw extract_system_messages path.
    """

    def test_stream_calls_scope_messages_for_general(self):
        """
        route_llm_stream must call _scope_messages before extract_system_messages.
        Inspects the call chain via mock to confirm ordering.
        """
        from core import llm as llm_mod
        call_order = []

        original_scope = llm_mod._scope_messages
        original_extract = llm_mod.extract_system_messages

        def spy_scope(messages, task_type):
            call_order.append("scope")
            return original_scope(messages, task_type)

        def spy_extract(messages):
            call_order.append("extract")
            return original_extract(messages)

        mock_stream_resp = MagicMock()
        mock_stream_resp.__iter__ = MagicMock(return_value=iter([]))
        mock_client = MagicMock()
        mock_client.chat.completions.create.return_value = mock_stream_resp

        with patch.object(llm_mod, "_scope_messages", side_effect=spy_scope), \
             patch.object(llm_mod, "extract_system_messages", side_effect=spy_extract), \
             patch("core.llm.OpenAI", return_value=mock_client):

            list(llm_mod.route_llm_stream(
                [{"role": "user", "content": "hello"}]
            ))

        assert "scope" in call_order, \
            "FAIL: route_llm_stream never calls _scope_messages — RC2 bypass still active"
        scope_idx = call_order.index("scope")
        extract_idx = call_order.index("extract")
        assert scope_idx < extract_idx, \
            "FAIL: _scope_messages must be called BEFORE extract_system_messages in stream path"


class TestProjectStructure:
    """
    Validates pytest can run without manual PYTHONPATH — conftest.py is present.
    """

    def test_conftest_exists_at_root(self):
        import pathlib
        conftest = pathlib.Path("conftest.py")
        assert conftest.exists(), (
            "conftest.py missing at project root. "
            "Run: echo 'import sys; from pathlib import Path; "
            "sys.path.insert(0, str(Path(__file__).parent))' > conftest.py"
        )

    def test_conftest_sets_sys_path(self):
        import pathlib
        src = pathlib.Path("conftest.py").read_text(encoding="utf-8")
        assert "sys.path" in src, "conftest.py must add project root to sys.path"

    def test_pytest_ini_exists(self):
        import pathlib
        has_ini = pathlib.Path("pytest.ini").exists()
        has_pyproject = pathlib.Path("pyproject.toml").exists()
        assert has_ini or has_pyproject, \
            "Need pytest.ini or pyproject.toml [tool.pytest.ini_options] for stable test discovery"
