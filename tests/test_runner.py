"""Runner: one conversation path, fallback with tools, honest stops."""
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from core.runner import run_conversation


def _msg(content=None, tool_calls=None):
    return SimpleNamespace(content=content, tool_calls=tool_calls,
                           model_dump=lambda exclude_none=True:
                           {"role": "assistant", "content": content or ""})


def _client(*msgs):
    client = MagicMock()
    client.chat.completions.create.side_effect = [
        SimpleNamespace(choices=[SimpleNamespace(message=m)]) for m in msgs]
    return client


def _tool_call(name="check_prices", args="{}"):
    return SimpleNamespace(id="1", function=SimpleNamespace(name=name,
                                                            arguments=args))


LANES = [{"label": "GLM", "model": "glm", "base_url": "x", "api_key": "k"},
         {"label": "Kimi", "model": "kimi", "base_url": "y", "api_key": "k"}]


def test_empty_primary_falls_back_with_tools():
    clients = {"glm": _client(_msg(content="EMPTY")),
               "kimi": _client(_msg(content="Відповідь Kimi."))}
    with patch("core.runner._client_for",
               side_effect=lambda lane: clients[lane["model"]]), \
         patch("core.runner.record_run"):
        answer, provider = run_conversation(
            [{"role": "user", "content": "привіт"}], lanes=LANES)
    assert answer == "Відповідь Kimi."
    assert provider == "Kimi"
    # fallback lane also received tools
    kwargs = clients["kimi"].chat.completions.create.call_args.kwargs
    assert kwargs.get("tools")


def test_both_models_fail_honest_answer_not_empty():
    clients = {"glm": _client(_msg(content="")),
               "kimi": _client(_msg(content="EMPTY"))}
    with patch("core.runner._client_for",
               side_effect=lambda lane: clients[lane["model"]]), \
         patch("core.runner.record_run"):
        answer, provider = run_conversation(
            [{"role": "user", "content": "привіт"}], lanes=LANES)
    assert answer.strip()
    assert "не відповіли" in answer


def test_step_limit_stops_and_reports_checkpoint():
    msgs = [_msg(tool_calls=[_tool_call(
        "company_financials", '{"n": %d}' % i)]) for i in range(2)]
    msgs.append(_msg(tool_calls=[_tool_call("edit_sheet", "{}")]))
    client = _client(*msgs)
    results = ["фінанси ok", "фінанси ok",
               "Записано і перевірено перечитуванням: рядки 7-11"]
    with patch("core.runner._client_for", return_value=client), \
         patch("core.chat_tools._run", side_effect=results), \
         patch("core.runner.record_run") as rec:
        answer, provider = run_conversation(
            [{"role": "user", "content": "заповни пропуски партією"}],
            lanes=LANES[:1], max_rounds=3)
    assert "ліміт кроків" in answer.lower()
    assert "company_financials×2" in answer
    assert "edit_sheet×1" in answer
    assert "Підтверджені результатами інструментів записи" in answer
    assert "рядки 7-11" in answer
    assert "задача не вважається завершеною" in answer
    assert "Що лишилося: невідомо" in answer
    assert "Продовжуй з чекпоінта" in answer
    assert "не повторюй підтверджені записи" in answer
    (entry,) = rec.call_args.args
    checkpoint = entry["checkpoint"]
    assert checkpoint["max_rounds"] == 3
    assert checkpoint["tools_grouped"] == {
        "company_financials": 2, "edit_sheet": 1}
    assert checkpoint["confirmed_writes"][0]["name"] == "edit_sheet"
    assert "Продовжуй з чекпоінта" in checkpoint["continuation"]


def test_text_tool_call_executed_once_markup_hidden():
    text = ("Пишу.<tool_call>record_screening_result<arg_key>company</arg_key>"
            "<arg_value>Airbnb</arg_value><arg_key>verdict</arg_key>"
            "<arg_value>спостерігати</arg_value></tool_call>")
    client = _client(_msg(content=text), _msg(content="Записано Airbnb."))
    with patch("core.runner._client_for", return_value=client), \
         patch("core.chat_tools._run",
               return_value="Записано і перевірено") as run, \
         patch("core.runner.record_run"):
        answer, _ = run_conversation(
            [{"role": "user", "content": "запиши"}], lanes=LANES[:1])
    assert run.call_count == 1
    assert "tool_call" not in answer


def test_false_write_claim_rewritten_by_fact():
    # Model claims success with no tool call at all.
    client = _client(_msg(content="Готово, записала у таблицю."),
                     _msg(content="Чесно: запису не було, інструмент не викликався."))
    with patch("core.runner._client_for", return_value=client), \
         patch("core.runner.record_run"):
        answer, _ = run_conversation(
            [{"role": "user", "content": "запиши Airbnb"}], lanes=LANES[:1])
    assert "записала у таблицю" not in answer
    assert "не було" in answer


def test_run_is_logged_with_input_tools_and_result():
    client = _client(_msg(tool_calls=[_tool_call()]),
                     _msg(content="Готово."))
    with patch("core.runner._client_for", return_value=client), \
         patch("core.chat_tools._run", return_value="ціни ok"), \
         patch("core.runner.record_run") as rec:
        run_conversation([{"role": "user", "content": "ціни?"}],
                         lanes=LANES[:1], channel="telegram")
    (entry,) = rec.call_args.args
    assert entry["channel"] == "telegram"
    assert entry["input"] == "ціни?"
    assert entry["tools"][0]["name"] == "check_prices"
    assert entry["result"] == "Готово."



def test_max_rounds_by_route():
    # Fast keeps the 17 Dec limit; analytical batch work hit 12 while
    # progressing on 21 Dec, so only that route gets 30.
    from core.runner import (MAX_ROUNDS, MAX_ROUNDS_ANALYTICAL,
                             MAX_ROUNDS_FAST, max_rounds_for)
    assert MAX_ROUNDS_FAST == 12
    assert MAX_ROUNDS_ANALYTICAL == 30
    assert MAX_ROUNDS == MAX_ROUNDS_FAST
    assert max_rounds_for("fast") == 12
    assert max_rounds_for("analytical") == 30


def test_analytical_task_may_use_more_than_twelve_rounds():
    msgs = [_msg(tool_calls=[_tool_call(args='{"n": %d}' % i)])
            for i in range(13)] + [_msg(content="Готово після 13.")]
    client = _client(*msgs)
    with patch("core.runner._client_for", return_value=client), \
         patch("core.chat_tools._run", return_value="ok"), \
         patch("core.runner.record_run") as rec:
        answer, _ = run_conversation(
            [{"role": "user",
              "content": "Проаналізуй компанії партією з висновком"}],
            lanes=LANES[:1])
    assert answer == "Готово після 13."
    (entry,) = rec.call_args.args
    assert entry["route"] == "analytical"
    assert entry["max_rounds"] == 30


def test_fast_task_still_stops_at_twelve_rounds():
    msgs = [_msg(tool_calls=[_tool_call(args='{"n": %d}' % i)])
            for i in range(12)]
    client = _client(*msgs)
    with patch("core.runner._client_for", return_value=client), \
         patch("core.chat_tools._run", return_value="ok") as run, \
         patch("core.runner.record_run") as rec:
        answer, _ = run_conversation(
            [{"role": "user", "content": "ціни"}], lanes=LANES[:1])
    assert "ліміт кроків (12 раундів" in answer
    assert "check_prices×12" in answer
    assert run.call_count == 12
    (entry,) = rec.call_args.args
    assert entry["route"] == "fast"
    assert entry["max_rounds"] == 12
    assert entry["checkpoint"]["tools_grouped"] == {"check_prices": 12}


def test_identical_calls_stop_early_without_progress():
    looping = _client(*[_msg(tool_calls=[_tool_call()])] * 12)
    with patch("core.runner._client_for", return_value=looping), \
         patch("core.chat_tools._run", return_value="ціни ok") as run, \
         patch("core.runner.record_run"):
        answer, _ = run_conversation(
            [{"role": "user", "content": "ціни"}], lanes=LANES[:1])
    assert "повторів" in answer
    assert "check_prices×2" in answer
    assert "Продовжуй з чекпоінта" in answer
    assert run.call_count == 2   # third identical call never executes


def test_varied_calls_may_use_more_than_six_rounds():
    msgs = [_msg(tool_calls=[_tool_call(args='{"n": %d}' % i)])
            for i in range(8)] + [_msg(content="Готово після восьми.")]
    client = _client(*msgs)
    with patch("core.runner._client_for", return_value=client), \
         patch("core.chat_tools._run", return_value="ok"), \
         patch("core.runner.record_run"):
        answer, _ = run_conversation(
            [{"role": "user", "content": "довге завдання"}],
            lanes=LANES[:1])
    assert answer == "Готово після восьми."


def test_every_write_tool_passes_claim_guard_on_success():
    # 21 Dec 2026: record_special_situation wrote the SPWH row, but the
    # guard's own stale list did not know the tool and rejected the
    # true "записано". One registry in chat_tools now; this test fails
    # when a new write-looking tool is added without registering it.
    from core.chat_tools import TOOLS, WRITE_TOOLS
    from core.runner import _claim_is_false, _WRITE_TOOLS
    assert _WRITE_TOOLS is WRITE_TOOLS
    names = {t["function"]["name"] for t in TOOLS}
    write_looking = {n for n in names if n.startswith(
        ("record_", "write_", "edit_", "create_", "move_", "delete_", "add_"))}
    write_looking.add("check_special_spreads")  # refreshes rows in place
    assert write_looking <= WRITE_TOOLS, write_looking - WRITE_TOOLS
    for name in sorted(WRITE_TOOLS):
        ok = [{"name": name, "result": "Записано і перевірено перечитуванням"}]
        assert not _claim_is_false("Записано SPWH.", ok), name
        failed = [{"name": name, "result": "запис НЕ підтвердився"}]
        assert _claim_is_false("Записано SPWH.", failed), name
    assert _claim_is_false("Записано SPWH.", [])
