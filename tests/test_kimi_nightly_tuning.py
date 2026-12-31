"""Kimi nightly tuning (31 Dec 2026): a slow Kimi synthesis timed out
150s x SDK-default 2 retries = ~7.5 min, blew GitHub's 600s curl, and
Render's 15-min spin-down killed the nightly mid-work. Fixes pinned
here: max_retries=0, synthesis timeout 90s, capped memory prompt,
workflow keepalive + longer curl."""
from pathlib import Path
from unittest.mock import MagicMock, patch

import core.llm as llm
from core.nightly import _MEMORY_PROMPT_CHARS, _memory_facts


def _ok_client():
    client = MagicMock()
    msg = MagicMock()
    msg.content = "ok"
    client.chat.completions.create.return_value.choices = [MagicMock(message=msg)]
    return client


def _nvidia_kwargs(task_type):
    with patch.object(llm, "NVIDIA_API_KEY", "test"), \
         patch.object(llm, "OpenAI", return_value=_ok_client()) as ctor:
        assert llm.call_nvidia(
            [{"role": "user", "content": "hi"}], task_type=task_type) == "ok"
    return ctor.call_args.kwargs


def test_synthesis_timeout_90_no_sdk_retries():
    kwargs = _nvidia_kwargs("synthesis")
    assert kwargs["timeout"] == 90
    assert kwargs["max_retries"] == 0


def test_research_keeps_150_no_sdk_retries():
    kwargs = _nvidia_kwargs("research")
    assert kwargs["timeout"] == 150
    assert kwargs["max_retries"] == 0


def test_openrouter_fallback_no_sdk_retries():
    with patch.object(llm, "OPENROUTER_API_KEY", "test"), \
         patch.object(llm, "OpenAI", return_value=_ok_client()) as ctor:
        assert llm.call_openrouter_model(
            [{"role": "user", "content": "hi"}], "google/gemini-2.5-flash-lite") == "ok"
    assert ctor.call_args.kwargs["max_retries"] == 0


def test_runner_lane_client_no_sdk_retries():
    from core.runner import _client_for
    lane = {"base_url": "https://integrate.api.nvidia.com/v1",
            "api_key": "test", "timeout": 180}
    with patch("openai.OpenAI") as ctor:
        _client_for(lane)
    assert ctor.call_args.kwargs["max_retries"] == 0
    assert ctor.call_args.kwargs["timeout"] == 180


def test_memory_facts_small_memory_unchanged():
    rows = [{"namespace": "user", "value": "fact one"},
            {"namespace": "agent", "value": "fact two"}]
    assert _memory_facts(rows) == "- [user] fact one\n- [agent] fact two"


def test_memory_facts_capped_and_sampled_across_namespaces():
    rows = ([{"namespace": "agent", "value": "a" * 500}] * 150
            + [{"namespace": "corrections", "value": "c" * 500}] * 150
            + [{"namespace": "user", "value": "u" * 500}] * 150)
    facts = _memory_facts(rows)
    assert len(facts) <= _MEMORY_PROMPT_CHARS + 300
    # Even sampling: later namespaces must not be blinded out.
    assert "[corrections]" in facts
    assert "[user]" in facts
    # Each value clipped to 240 chars.
    assert "a" * 241 not in facts


def test_nightly_workflow_keepalive_and_longer_curl():
    text = (Path(__file__).resolve().parents[1]
            / ".github" / "workflows" / "nightly.yml").read_text()
    assert "-m 840" in text
    assert "-m 600" not in text
    assert "KEEPALIVE" in text
    assert "sleep 240" in text
    assert "/health" in text
