"""Tests for core/sandbox.py — all mocked, no live E2B, no real keys."""
import sys
import types
from unittest.mock import MagicMock

import pytest

from core import sandbox as sb


def _fake_execution(stdout=None, stderr=None, text=None, error=None):
    ex = types.SimpleNamespace()
    ex.logs = types.SimpleNamespace(stdout=stdout or [], stderr=stderr or [])
    ex.text = text
    ex.error = error
    return ex


@pytest.fixture
def fake_e2b(monkeypatch):
    """Install a fake e2b_code_interpreter module; return (Sandbox, instance)."""
    instance = MagicMock()
    instance.run_code.return_value = _fake_execution(stdout=["hello\n"], text="42")
    sandbox_cls = MagicMock()
    sandbox_cls.create.return_value = instance
    module = types.ModuleType("e2b_code_interpreter")
    module.Sandbox = sandbox_cls
    monkeypatch.setitem(sys.modules, "e2b_code_interpreter", module)
    monkeypatch.setenv("E2B_API_KEY", "test-key-not-real")
    # Other secrets present on the Render side must never be forwarded.
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "must-not-leak")
    monkeypatch.setenv("EDINETDB_API_KEY", "must-not-leak-either")
    return sandbox_cls, instance


def test_missing_key_is_honest_unavailable(monkeypatch):
    monkeypatch.delenv("E2B_API_KEY", raising=False)
    out = sb.run_in_sandbox("print(1)")
    assert "недоступна" in out and "E2B_API_KEY" in out


def test_empty_and_oversized_code(fake_e2b):
    assert "порожній" in sb.run_in_sandbox("   ")
    assert "завеликий" in sb.run_in_sandbox("x" * (sb.MAX_CODE_CHARS + 1))
    fake_e2b[0].create.assert_not_called()


def test_success_path_and_kill(fake_e2b):
    sandbox_cls, instance = fake_e2b
    out = sb.run_in_sandbox("print('hello')\n42")
    assert "hello" in out and "42" in out
    instance.kill.assert_called_once_with()
    # Sandbox lifetime + execution timeout are the hard limits.
    create_kwargs = sandbox_cls.create.call_args.kwargs
    assert create_kwargs["timeout"] == sb.SANDBOX_LIFETIME_SECONDS
    assert create_kwargs["allow_internet_access"] is False
    assert instance.run_code.call_args.kwargs["timeout"] == 60


def test_no_env_forwarding(fake_e2b):
    sandbox_cls, instance = fake_e2b
    sb.run_in_sandbox("import os; print(os.environ)")
    # Neither create nor run_code receives envs at all.
    assert "envs" not in sandbox_cls.create.call_args.kwargs
    assert "envs" not in instance.run_code.call_args.kwargs
    # The API key goes only to create() for authentication, nowhere else.
    assert sandbox_cls.create.call_args.kwargs["api_key"] == "test-key-not-real"
    assert "test-key-not-real" not in str(instance.run_code.call_args)
    assert "must-not-leak" not in str(sandbox_cls.create.call_args)
    assert "must-not-leak" not in str(instance.run_code.call_args)


def test_code_error_returns_traceback_and_kills(fake_e2b):
    _, instance = fake_e2b
    err = types.SimpleNamespace(traceback="TypeError: unhashable type: 'slice'")
    instance.run_code.return_value = _fake_execution(error=err)
    out = sb.run_in_sandbox("bad code")
    assert "unhashable type: 'slice'" in out
    instance.kill.assert_called_once_with()


def test_exception_path_kills_sandbox(fake_e2b):
    _, instance = fake_e2b
    instance.run_code.side_effect = RuntimeError("api down")
    out = sb.run_in_sandbox("print(1)")
    assert "не спрацювала" in out and "api down" in out
    instance.kill.assert_called_once_with()


def test_timeout_path_kills_sandbox(fake_e2b):
    _, instance = fake_e2b
    instance.run_code.side_effect = TimeoutError()
    out = sb.run_in_sandbox("while True: pass", timeout_seconds=10)
    assert "не вклався у 10 с" in out
    instance.kill.assert_called_once_with()


def test_timeout_is_clamped(fake_e2b):
    _, instance = fake_e2b
    sb.run_in_sandbox("print(1)", timeout_seconds=9999)
    assert instance.run_code.call_args.kwargs["timeout"] == 60


def test_output_truncation(fake_e2b):
    _, instance = fake_e2b
    instance.run_code.return_value = _fake_execution(stdout=["x" * 50_000])
    out = sb.run_in_sandbox("print('x' * 50000)")
    assert len(out) < 9_000 and "обрізано" in out


def test_kill_failure_does_not_crash(fake_e2b):
    _, instance = fake_e2b
    instance.kill.side_effect = RuntimeError("already dead")
    out = sb.run_in_sandbox("print('hello')")
    assert "hello" in out


def test_tool_registered_in_chat_tools():
    from core.chat_tools import TOOLS
    names = [t["function"]["name"] for t in TOOLS]
    assert "run_in_sandbox" in names
    tool = next(t for t in TOOLS if t["function"]["name"] == "run_in_sandbox")
    assert tool["function"]["parameters"]["required"] == ["code"]
    desc = tool["function"]["description"]
    assert "NO access to API keys" in desc
    assert "Ruslana's word" in desc
