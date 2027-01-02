"""2 Jan 2027: GLM analytical first, Nemotron second, Kimi 60s
last; lane/tool/completion/failure logging; queued task visible;
typing failure logged once per streak. Mocks only, no network."""
import logging
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import telegram_bot
from core.runner import run_conversation


def _msg(content=None, tool_calls=None):
    return SimpleNamespace(
        content=content, tool_calls=tool_calls,
        model_dump=lambda exclude_none=True:
        {"role": "assistant", "content": content or ""})


def _client(*msgs):
    c = MagicMock()
    c.chat.completions.create.side_effect = [
        SimpleNamespace(choices=[SimpleNamespace(message=m)])
        for m in msgs]
    return c


LANES = [{"label": "OpenRouter/glm", "kind": "glm", "model": "glm-x",
          "timeout": 180},
         {"label": "NVIDIA/Nemotron", "kind": "nemotron",
          "model": "nemotron-x", "timeout": 180}]


def test_lane_tool_completion_logged(caplog):
    tc = SimpleNamespace(
        id="1", function=SimpleNamespace(
            name="scan_event_calendar", arguments="{}"))
    clients = {"glm": _client(_msg(tool_calls=[tc]),
                              _msg("Події знайдено.")),
               "nemotron": _client(_msg("не мала"))}
    with caplog.at_level(logging.INFO, logger="core.runner"), \
         patch("core.runner._client_for",
               side_effect=lambda lane: clients[lane["kind"]]), \
         patch("core.runner.record_run"), \
         patch("core.chat_tools._run", return_value="3 події"):
        answer, provider = run_conversation(
            [{"role": "user", "content": "Проаналізуй події"}],
            lanes=LANES, channel="telegram")
    assert answer == "Події знайдено."
    log = caplog.text
    assert "runner lane start" in log and "model=glm-x" in log
    assert "runner tool start" in log
    assert "tool=scan_event_calendar" in log
    assert "runner tool done" in log
    assert "runner lane done" in log
    assert "runner completion" in log


def test_all_lanes_failed_logged_as_something_went_wrong(caplog):
    bad = MagicMock()
    bad.chat.completions.create.side_effect = TimeoutError("slow")
    clients = {"glm": bad, "nemotron": bad}
    with caplog.at_level(logging.INFO, logger="core.runner"), \
         patch("core.runner._client_for",
               side_effect=lambda lane: clients[lane["kind"]]), \
         patch("core.runner.record_run"):
        answer, provider = run_conversation(
            [{"role": "user", "content": "Проаналізуй"}],
            lanes=LANES, channel="telegram")
    assert "Моделі не відповіли" in answer
    assert "FAILED" in caplog.text
    assert "ALL LANES FAILED" in caplog.text
    assert "something went wrong" in caplog.text


def test_taken_sent_before_queue_turn():
    order = []

    @contextmanager
    def fake_turn(session_id):
        order.append("turn")
        yield

    with patch.object(telegram_bot, "session_turn", fake_turn), \
         patch.object(telegram_bot, "save_message"), \
         patch.object(telegram_bot, "process_user_message",
                      return_value={"answer": "Готово."}), \
         patch.object(telegram_bot, "send_chat_action"), \
         patch.object(telegram_bot, "send_message",
                      side_effect=lambda cid, t: order.append(t)):
        telegram_bot.process_text_and_reply(222, 111, "задача")
    # «Взяв» first, only then the (possibly blocking) queue turn.
    assert order[0] == telegram_bot.TAKEN_STATUS
    assert order[1] == "turn"


def test_typing_failure_logged_once_per_streak(caplog, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")
    telegram_bot._chat_action_failures = 0
    client = MagicMock()
    client.post.side_effect = OSError(101, "Network is unreachable")
    with caplog.at_level(logging.WARNING, logger="telegram_bot"), \
         patch.object(telegram_bot, "_get_chat_action_client",
                      return_value=client):
        for _ in range(3):
            telegram_bot.send_chat_action(222)
    assert caplog.text.count("sendChatAction FAILED") == 1
    telegram_bot._chat_action_failures = 0
