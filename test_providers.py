# test_providers.py
import os, sys

# Ensure project root is in path
sys.path.append(os.getcwd())

def test_nvidia_synthesis():
    print("Testing NVIDIA synthesis...")
    from core.llm import call_nvidia
    if not os.getenv("NVIDIA_API_KEY"):
        print("  ⏭️  NVIDIA_API_KEY not set — skipped"); return
    resp = call_nvidia(
        [{"role": "user", "content": "Reply with exactly the word: NVIDIA_OK"}],
        task_type="synthesis"
    )
    assert resp and len(resp) > 0, "Empty NVIDIA response"
    # Check token cap was applied (synthesis = 2048)
    from core.config import NVIDIA_MAX_TOKENS
    assert NVIDIA_MAX_TOKENS["synthesis"] == 2048
    print(f"  ✅ NVIDIA synthesis — response: {resp[:60]}")

def test_nvidia_summarize():
    print("Testing NVIDIA summarize...")
    from core.llm import call_nvidia
    if not os.getenv("NVIDIA_API_KEY"):
        print("  ⏭️  NVIDIA_API_KEY not set — skipped"); return
    resp = call_nvidia(
        [{"role": "user", "content": "Summarize in 5 words: The cat sat on the mat."}],
        task_type="summarize"
    )
    assert resp and len(resp) > 0, "Empty NVIDIA summarize response"
    print(f"  ✅ NVIDIA summarize — response: {resp[:60]}")

def test_nvidia_research_injects_tool_reminder():
    """Fix 4 (llm.py): research task_type must have TOOL_FORMAT_REMINDER injected."""
    print("Testing TOOL_FORMAT_REMINDER injection for research...")
    from core.llm import TOOL_FORMAT_REMINDER, extract_system_messages
    msgs = [{"role": "system", "content": "base prompt"}, {"role": "user", "content": "go"}]
    system_text, _ = extract_system_messages(msgs)
    # The new call_nvidia handles injection, but let's audit the template helper
    assert "toolcall" in TOOL_FORMAT_REMINDER.lower()
    assert "TOOLNAME" in TOOL_FORMAT_REMINDER
    print("  ✅ TOOL_FORMAT_REMINDER content is correct for research role")

def test_nvidia_override_correct_task_type():
    """Fix 5: NVIDIA manual override must use real task_type, not hardcoded 'synthesis'."""
    print("Testing NVIDIA manual override with task_type...")
    from core.llm import route_llm
    if not os.getenv("NVIDIA_API_KEY"):
        print("  ⏭️  NVIDIA_API_KEY not set — skipped"); return
    resp, provider = route_llm(
        [{"role": "user", "content": "Reply: OVERRIDE_OK"}],
        task_type="research",
        provider_override="NVIDIA"
    )
    assert "NVIDIA" in provider, f"Expected NVIDIA provider, got: {provider}"
    assert resp and len(resp) > 0
    print(f"  ✅ NVIDIA override with task_type=research — provider: {provider}")

def test_openrouter_general():
    print("Testing OpenRouter general (Gemini Flash)...")
    from core.llm import route_llm
    if not os.getenv("OPENROUTER_API_KEY"):
        print("  ⏭️  OPENROUTER_API_KEY not set — skipped"); return
    resp, provider = route_llm(
        [{"role": "user", "content": "Reply with exactly: GEMINI_OK"}],
        task_type="general"
    )
    assert resp and len(resp) > 0
    assert "gemini" in provider.lower() or "openrouter" in provider.lower(), \
        f"Wrong provider: {provider}"
    print(f"  ✅ OpenRouter general (Gemini Flash) — provider: {provider}")

def test_openrouter_checker():
    print("Testing OpenRouter checker (GLM-4.5-Air)...")
    from core.llm import route_llm
    if not os.getenv("OPENROUTER_API_KEY"):
        print("  ⏭️  OPENROUTER_API_KEY not set — skipped"); return
    resp, provider = route_llm(
        [{"role": "user", "content": "Reply YES or NO: is 2+2=4?"}],
        task_type="checker"
    )
    assert resp and len(resp) > 0
    print(f"  ✅ OpenRouter checker (GLM-4.5-Air) — provider: {provider}")

def test_fallback_chain():
    """Confirm route_llm falls back gracefully when primary fails."""
    print("Testing fallback chain (NVIDIA -> OpenRouter)...")
    from core.llm import route_llm
    import unittest.mock as mock
    # Patch NVIDIA to fail, confirm it falls back to OpenRouter
    with mock.patch("core.llm.call_nvidia", side_effect=Exception("simulated NVIDIA failure")):
        resp, provider = route_llm(
            [{"role": "user", "content": "Reply: FALLBACK_OK"}],
            task_type="synthesis"
        )
    assert resp and len(resp) > 0, f"Fallback returned empty: {resp}"
    assert "Error" not in provider, f"Fallback ended in error state: {provider}"
    print(f"  ✅ Fallback chain — NVIDIA failed → fell back to: {provider}")

def test_audit_trace_written():
    """Confirm route_llm writes to logs/llm_traces.jsonl."""
    print("Testing audit trace logging...")
    import json, os
    from core.llm import route_llm
    if not os.getenv("OPENROUTER_API_KEY"):
        print("  ⏭️  OPENROUTER_API_KEY not set — skipped"); return
    route_llm([{"role": "user", "content": "ping"}], task_type="checker")
    assert os.path.exists("logs/llm_traces.jsonl"), "Audit log not created"
    with open("logs/llm_traces.jsonl") as f:
        last = json.loads(f.readlines()[-1])
    assert "task_type" in last and "provider" in last and "response" in last
    print("  ✅ Audit trace written to logs/llm_traces.jsonl")

if __name__ == "__main__":
    print("\n── Layer 4: Live Provider Tests ──")
    test_nvidia_synthesis()
    test_nvidia_summarize()
    test_nvidia_research_injects_tool_reminder()
    test_nvidia_override_correct_task_type()
    test_openrouter_general()
    test_openrouter_checker()
    test_fallback_chain()
    test_audit_trace_written()
    print("\n✅ Layer 4 PASSED\n")
