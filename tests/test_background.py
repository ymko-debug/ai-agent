"""Daytime background review: tied to new data, gates in code,
NVIDIA only for judgment, proposals shelf, live chat priority.
Cases from the 2026-12-17 plan, real failures of 15-17 Dec."""
import json
import os
from unittest.mock import MagicMock, patch

import core.background as bg
from core.signals import (conversation_finished, conversation_started,
                          reset_conversation_activity)

HEADER = "Дата | Компанія | Тікер | Ціна | P/E | Збиткові роки | Вердикт | Біда | Джерело"


def _sheet(rows):
    return True, "\n".join([HEADER] + [" | ".join(r) for r in rows])


ROW = ["2026-12-16", "ECHO TRADING", "7427.T", "785", "нема даних",
       "0", "спостерігати", "", "EDINET 2026-12-16"]


class FakeMemory:
    """In-memory corememory: namespace -> {key: value}."""
    def __init__(self):
        self.data = {}

    def get(self, namespace=None):
        if namespace:
            return [{"namespace": namespace, "key": k, "value": v}
                    for k, v in sorted(self.data.get(namespace, {}).items())]
        return [{"namespace": ns, "key": k, "value": v}
                for ns, items in self.data.items()
                for k, v in sorted(items.items())]

    def update(self, namespace, key, value, **kw):
        self.data.setdefault(namespace, {})[key] = value
        return True

    def delete(self, namespace, key):
        return self.data.get(namespace, {}).pop(key, None) is not None


def _run(mem, sheet_rows=(), model=None, chat_id="123"):
    """Run background with mocked db/sheet/model/telegram.
    Returns (result, mocks dict)."""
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
         patch.dict(os.environ, {"TELEGRAM_ALLOWED_USER_IDS": chat_id}):
        result = bg.run_background()
    return result, {"model": model, "send": send}


def _seed_marker(mem, sheet_rows=()):
    """Marker as if sheet_rows were already seen, nothing else."""
    data = {"runs": [], "sheet_rows": [list(r) for r in sheet_rows],
            "shelves": {"notes": {}, "skills": {}, "corrections": {}}}
    mem.update("background", "seen", json.dumps(bg._marker_of(data)))


def test_quiet_day_no_new_data_no_model_no_message():
    mem = FakeMemory()
    _seed_marker(mem, [ROW])
    result, mocks = _run(mem, sheet_rows=[ROW])
    assert result["sent"] is False
    assert "нових даних нема" in result["text"]
    mocks["model"].assert_not_called()
    mocks["send"].assert_not_called()


def test_new_clean_row_gates_close_no_model_marker_moves():
    mem = FakeMemory()
    _seed_marker(mem, [])
    result, mocks = _run(mem, sheet_rows=[ROW])
    mocks["model"].assert_not_called()   # nothing to judge
    mocks["send"].assert_not_called()
    assert result["proposals"] == []
    # marker moved: same data next window is quiet
    result2, mocks2 = _run(mem, sheet_rows=[ROW])
    assert "нових даних нема" in result2["text"]
    mocks2["model"].assert_not_called()


def test_duplicates_found_by_code_proposal_has_tickers():
    mem = FakeMemory()
    _seed_marker(mem, [ROW])
    dup = list(ROW)
    dup[0] = "2026-12-17"
    model = MagicMock(return_value=("все чисто", "NVIDIA"))
    result, mocks = _run(mem, sheet_rows=[ROW, dup], model=model)
    assert any("7427.T" in p and "Дублікати" in p
               for p in result["proposals"])
    mocks["send"].assert_called_once()
    shelf = mem.get("proposals")
    assert len(shelf) == 1


def test_repeated_error_in_run_log_proposed():
    mem = FakeMemory()
    _seed_marker(mem, [])
    for i in (1, 2):
        mem.update("run_log", f"20261217090{i}00000000", json.dumps({
            "ts": "17.12 09:00 UTC", "channel": "telegram",
            "model": "GLM", "fallback": False, "tools": [],
            "errors": ["порожня відповідь EMPTY"], "result": "x"}))
    result, mocks = _run(mem, sheet_rows=[])
    assert any("Повторна помилка" in p and "EMPTY" in p
               for p in result["proposals"])


def test_live_conversation_skips_marker_not_moved():
    mem = FakeMemory()
    _seed_marker(mem, [])
    reset_conversation_activity()
    conversation_started()
    try:
        model = MagicMock(return_value=("все чисто", "NVIDIA"))
        with patch("core.db.get_core_memory", side_effect=mem.get), \
             patch("core.llm.route_llm", model):
            result = bg.run_background()
    finally:
        conversation_finished()
        reset_conversation_activity()
    assert result["skipped"] is True
    model.assert_not_called()
    # marker unchanged: still the seeded empty marker
    marker = json.loads(mem.data["background"]["seen"])
    assert marker["sheet_rows"] == []


def test_recent_conversation_also_skips():
    mem = FakeMemory()
    reset_conversation_activity()
    conversation_started()
    conversation_finished()   # just now, <10 min
    try:
        with patch("core.db.get_core_memory", side_effect=mem.get):
            result = bg.run_background()
    finally:
        reset_conversation_activity()
    assert result["skipped"] is True


def test_nvidia_failure_silence_marker_not_moved():
    mem = FakeMemory()
    _seed_marker(mem, [])
    mem.update("notes", "lesson", "нова нотатка про помилку")
    model = MagicMock(side_effect=RuntimeError("429 rate limit"))
    result, mocks = _run(mem, sheet_rows=[], model=model)
    assert result["skipped"] is True
    assert result["sent"] is False
    mocks["send"].assert_not_called()
    marker = json.loads(mem.data["background"]["seen"])
    assert marker["shelves"]["notes"] == {}   # not moved


def test_nvidia_empty_answer_is_failure_not_silence_forever():
    mem = FakeMemory()
    _seed_marker(mem, [])
    mem.update("notes", "lesson", "нова нотатка")
    model = MagicMock(return_value=("", "NVIDIA"))
    result, mocks = _run(mem, sheet_rows=[], model=model)
    assert result["skipped"] is True
    mocks["send"].assert_not_called()


def test_same_proposal_not_duplicated_or_resent():
    mem = FakeMemory()
    _seed_marker(mem, [ROW])
    dup = list(ROW)
    dup[0] = "2026-12-17"
    result, mocks = _run(mem, sheet_rows=[ROW, dup])
    assert len(result["proposals"]) == 1
    # another new duplicate row next window: same finding text shape
    # with higher count is new, but identical model proposal is not
    model = MagicMock(return_value=(
        "- " + result["proposals"][0], "NVIDIA"))
    mem.update("notes", "n2", "ще нотатка")
    result2, mocks2 = _run(mem, sheet_rows=[ROW, dup], model=model)
    assert result2["proposals"] == []
    mocks2["send"].assert_not_called()
    assert len(mem.get("proposals")) == 1


def test_model_gets_no_write_tools_and_no_sheet_write():
    mem = FakeMemory()
    _seed_marker(mem, [])
    mem.update("notes", "lesson", "нотатка для судження")
    model = MagicMock(return_value=("- пропозиція одна", "NVIDIA"))
    with patch("core.sheet_results.append_rows") as append_rows, \
         patch("core.sheet_results.edit_sheet", create=True) as edit:
        result, mocks = _run(mem, sheet_rows=[], model=model)
    kwargs = model.call_args.kwargs
    assert "tools" not in kwargs
    assert kwargs.get("task_type") == "synthesis"
    append_rows.assert_not_called()
    edit.assert_not_called()
    assert result["proposals"] == ["пропозиція одна"]


def test_proposals_command_without_model():
    mem = FakeMemory()
    mem.update("proposals", "20261217141700000000-0", json.dumps(
        {"date": "17.12.2026", "text": "підняти урок EMPTY у код"}))
    model = MagicMock()
    with patch("core.db.get_core_memory", side_effect=mem.get), \
         patch("core.llm.route_llm", model):
        answer = bg.handle_proposals_command("пропозиції")
    assert "EMPTY" in answer["answer"]
    model.assert_not_called()
    assert bg.handle_proposals_command("привіт") is None


def test_proposals_shelf_trimmed_to_ten():
    mem = FakeMemory()
    for i in range(12):
        mem.update("proposals", f"2026120100000000000{i}-0", json.dumps(
            {"date": "01.12.2026", "text": f"стара {i}"}))
    with patch("core.db.get_core_memory", side_effect=mem.get), \
         patch("core.db.update_core_memory", side_effect=mem.update), \
         patch("core.db.delete_core_memory", side_effect=mem.delete):
        bg._save_proposals(["нова пропозиція"])
    assert len(mem.get("proposals")) == 10


def test_own_run_log_entries_do_not_retrigger():
    mem = FakeMemory()
    _seed_marker(mem, [])
    mem.update("run_log", "20261217141700000000", json.dumps({
        "ts": "17.12 13:17 UTC", "channel": "background",
        "model": "NVIDIA/Nemotron", "fallback": False, "tools": [],
        "errors": [], "result": "Фон: нових даних нема."}))
    result, mocks = _run(mem, sheet_rows=[])
    assert "нових даних нема" in result["text"]
    mocks["model"].assert_not_called()
