"""/improve on demand (19.12.2026): no daily schedule, NVIDIA only
on the press, plain non-repeating proposals, honest empty answer."""
import json
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import core.background as bg
from core.signals import reset_conversation_activity
from tests.test_background import FakeMemory, ROW, _seed_marker, _sheet


def _improve(mem, sheet_rows=(), model=None):
    reset_conversation_activity()
    model = model or MagicMock(return_value=("все чисто", "NVIDIA"))
    send = MagicMock()
    with patch("core.db.get_core_memory", side_effect=mem.get), \
         patch("core.db.update_core_memory", side_effect=mem.update), \
         patch("core.db.delete_core_memory", side_effect=mem.delete), \
         patch("core.sheet_results.read_rows",
               return_value=_sheet(list(sheet_rows))), \
         patch("core.llm.route_llm", model), \
         patch("telegram_bot.send_message", send), \
         patch("core.run_log.record_run"), \
         patch.dict(os.environ, {"TELEGRAM_ALLOWED_USER_IDS": "123"}):
        result = bg.run_background(trigger="improve")
    return result, model, send


def test_no_daily_schedule_in_workflow():
    text = (Path(__file__).parent.parent
            / ".github/workflows/background.yml").read_text()
    assert "schedule:" not in text
    assert "cron:" not in text
    assert "workflow_dispatch:" in text  # manual test only


def test_improve_nothing_new_honest_no_model():
    mem = FakeMemory()
    _seed_marker(mem, [ROW])
    result, model, send = _improve(mem, sheet_rows=[ROW])
    assert "Нічого нового" in result["text"]
    assert result["proposals"] == []
    model.assert_not_called()  # NVIDIA only when there is material
    send.assert_not_called()   # caller replies, no separate message


def test_improve_new_data_plain_proposals_max3():
    mem = FakeMemory()
    mem.update("notes", "lesson", "Нова нотатка про перевірку цін.")
    model = MagicMock(return_value=(
        "- Варто щовечора звіряти ціни з межами, щоб не пропустити "
        "падіння.\n"
        "- Додай Cache-Control: no-cache у core.sheet_results.read_rows "
        "через GET без trust_env.\n"
        "- Короткий підсумок тижня допоможе бачити зміни одним поглядом.",
        "NVIDIA"))
    result, model, send = _improve(mem, model=model)
    model.assert_called_once()  # one NVIDIA request on the press
    assert len(result["proposals"]) == 2  # technical repeat dropped
    assert "Що можна вдосконалити (2)" in result["text"]
    assert "Cache-Control" not in result["text"]
    send.assert_not_called()


def test_improve_model_failure_honest_marker_stays():
    mem = FakeMemory()
    mem.update("notes", "lesson", "Нова нотатка.")
    model = MagicMock(side_effect=RuntimeError("429"))
    result, model, send = _improve(mem, model=model)
    assert "не відповіла" in result["text"]
    assert "seen" not in mem.data.get("background", {})


def test_telegram_improve_command_routed_in_code():
    import telegram_bot
    assert "/improve" in telegram_bot.COMMANDS
    assert "/improve" in telegram_bot.HELP_TEXT
    tasks = MagicMock()
    update = {"message": {"chat": {"id": 5}, "from": {"id": 7},
                          "text": "/improve"}}
    with patch.object(telegram_bot, "_allowed_user_ids",
                      return_value={7}):
        telegram_bot.queue_update(tasks, update)
    fn = tasks.add_task.call_args[0][0]
    assert fn is telegram_bot.process_improve_and_reply
