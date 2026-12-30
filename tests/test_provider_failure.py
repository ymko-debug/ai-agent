"""Provider failure patch, 30 Dec 2026 night report.

NVIDIA and the OpenRouter fallback both returned None content, the
code discarded finish_reason/usage, the GLM fallback was mislabelled
"Gemini Flash", Claude had no credit, and the failed night was marked
completed so the backup run skipped its retry.
"""
import logging
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

import core.llm as llm
from core.llm import LLMError, _empty_content_error, _shrink_messages, route_llm


def _empty_resp(finish_reason="length"):
    return SimpleNamespace(
        choices=[SimpleNamespace(
            finish_reason=finish_reason,
            message=SimpleNamespace(content=None))],
        usage=SimpleNamespace(
            prompt_tokens=9000, completion_tokens=2048, total_tokens=11048,
            completion_tokens_details=SimpleNamespace(reasoning_tokens=2048)))


def test_empty_content_logs_finish_reason_and_usage(caplog):
    with caplog.at_level(logging.WARNING, logger="core.llm"):
        err = _empty_content_error("NVIDIA", "nvidia/nemotron-x", _empty_resp())
    assert isinstance(err, LLMError)
    assert "finish_reason=length" in str(err)
    assert "reasoning_tokens" in str(err) and "2048" in str(err)
    assert "finish_reason=length" in caplog.text
    assert "nvidia/nemotron-x" in caplog.text


def test_call_nvidia_empty_raises_with_reason():
    client = MagicMock()
    client.chat.completions.create.return_value = _empty_resp("content_filter")
    with patch.object(llm, "NVIDIA_API_KEY", "nv-key"), \
         patch.object(llm, "OpenAI", return_value=client):
        with pytest.raises(LLMError, match="content_filter"):
            llm.call_nvidia([{"role": "user", "content": "hi"}],
                            task_type="synthesis")


def test_synthesis_uses_kimi_analytical_model():
    # 30 Dec 2026 switch: synthesis primary is Kimi K3.1 Pro on the
    # NVIDIA endpoint, not Nemotron.
    client = MagicMock()
    client.chat.completions.create.return_value = SimpleNamespace(
        choices=[SimpleNamespace(
            finish_reason="stop",
            message=SimpleNamespace(content="готово"))], usage=None)
    with patch.object(llm, "NVIDIA_API_KEY", "nv-key"), \
         patch.object(llm, "OpenAI", return_value=client):
        assert llm.call_nvidia(
            [{"role": "user", "content": "hi"}],
            task_type="synthesis") == "готово"
    kwargs = client.chat.completions.create.call_args.kwargs
    assert kwargs["model"] == "moonshotai/kimi-k3.1-pro"


def test_shrink_messages_clips_long_body_keeps_system():
    msgs = [{"role": "system", "content": "s" * 50000},
            {"role": "user", "content": "a" * 40000}]
    out = _shrink_messages(msgs, max_chars=12000)
    assert len(out[0]["content"]) == 50000
    assert len(out[1]["content"]) < 13000
    assert "обрізано" in out[1]["content"]


def _route_synthesis(openrouter_side_effect):
    with patch.object(llm, "NVIDIA_API_KEY", "nv-key"), \
         patch.object(llm, "OPENROUTER_API_KEY", "or-key"), \
         patch.object(llm, "CLAUDE_API_KEY", ""), \
         patch.object(llm, "call_nvidia",
                      side_effect=LLMError("NVIDIA empty")), \
         patch.object(llm, "call_openrouter_model",
                      side_effect=openrouter_side_effect) as or_call:
        answer, provider = route_llm(
            [{"role": "user", "content": "x" * 40000}], task_type="synthesis")
    return answer, provider, or_call


def test_synthesis_fallback_is_gemini_flash_lite_not_glm():
    answer, provider, or_call = _route_synthesis(lambda *a, **k: "готово")
    assert answer == "готово"
    model = or_call.call_args.args[1]
    assert model == llm.OPENROUTER_MODEL_PLANNER
    assert "gemini" in model and "glm" not in model
    assert provider == f"OpenRouter/{model}"


def test_synthesis_fallback_retries_once_with_shrunk_prompt():
    calls = []

    def flaky(messages, model, max_tokens=None):
        calls.append((messages, model, max_tokens))
        if len(calls) == 1:
            raise LLMError("empty content finish_reason=length")
        return "після обрізки"

    answer, provider, _ = _route_synthesis(flaky)
    assert answer == "після обрізки"
    assert provider.endswith("-shrunk-retry")
    assert len(calls) == 2
    assert len(calls[1][0][-1]["content"]) < len(calls[0][0][-1]["content"])


def test_no_misleading_gemini_flash_label_in_llm():
    import pathlib
    src = pathlib.Path(llm.__file__).read_text()
    assert "gemini-flash" not in src
    assert "falling back to Gemini Flash" not in src


# ── Nightly: synthesis failure must not mark the day completed ──────

def test_memory_section_reports_synthesis_failure():
    from core.nightly import _memory_section
    rows = [{"namespace": "corrections", "key": "a", "value": "правило"}]
    with patch("core.db.get_core_memory", return_value=rows), \
         patch("core.llm.route_llm",
               return_value=("All providers failed. Check API keys and logs.",
                             "Error")):
        text, ok = _memory_section()
    assert ok is False
    assert "не вдався" in text


def test_nightly_not_completed_when_synthesis_fails():
    from core import nightly
    with patch.object(nightly, "_already_completed_today", return_value=False), \
         patch.object(nightly, "_event_section", return_value=""), \
         patch.object(nightly, "_price_section", return_value="PRICES"), \
         patch.object(nightly, "_memory_section",
                      return_value=("🧠 не вдався", False)), \
         patch.object(nightly, "_corrections_section", return_value=""), \
         patch.object(nightly, "_netnet_section", return_value="NETNET"), \
         patch.object(nightly, "_special_section", return_value=""), \
         patch.object(nightly, "_mark_completed") as mark, \
         patch.dict("os.environ", {"TELEGRAM_ALLOWED_USER_IDS": ""}):
        r = nightly.run_nightly()
    assert r["synthesis_ok"] is False
    assert r["completed"] is False
    mark.assert_not_called()


def test_nightly_completed_when_synthesis_ok():
    from core import nightly
    with patch.object(nightly, "_already_completed_today", return_value=False), \
         patch.object(nightly, "_event_section", return_value=""), \
         patch.object(nightly, "_price_section", return_value="PRICES"), \
         patch.object(nightly, "_memory_section",
                      return_value=("🧠 Пам'ять чиста.", True)), \
         patch.object(nightly, "_corrections_section", return_value=""), \
         patch.object(nightly, "_netnet_section", return_value="NETNET"), \
         patch.object(nightly, "_special_section", return_value=""), \
         patch.object(nightly, "_mark_completed") as mark, \
         patch.dict("os.environ", {"TELEGRAM_ALLOWED_USER_IDS": ""}):
        r = nightly.run_nightly()
    assert r["completed"] is True
    mark.assert_called_once()
