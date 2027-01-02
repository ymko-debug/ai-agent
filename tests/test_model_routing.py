"""Model routing: GLM first, Nemotron second, Kimi 60s last.

Ruslana, 2026-12-17: a strong model for analysis (long is fine,
wrong is not), GLM Flash where speed matters. Kimi as analytical
primary timed out live 3/3 (31 Dec-2 Jan), so 2 Jan 2027 GLM is
analytical first, Nemotron second, Kimi last at 60s, never
primary. Rules in code, no classifier
model; every lane keeps a fallback so a wrong guess or a dead lane
never blocks the live conversation.
"""
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from core.runner import classify_task, lanes_for, run_conversation


def _msg(content=None):
    return SimpleNamespace(content=content, tool_calls=None,
                           model_dump=lambda exclude_none=True:
                           {"role": "assistant", "content": content or ""})


def _client(*msgs):
    client = MagicMock()
    client.chat.completions.create.side_effect = [
        SimpleNamespace(choices=[SimpleNamespace(message=m)]) for m in msgs]
    return client


def _failing_client(error):
    client = MagicMock()
    client.chat.completions.create.side_effect = error
    return client


def _keys():
    return patch.multiple(
        "core.config", OPENROUTER_API_KEY="or-key",
        NVIDIA_API_KEY="nv-key",
        OPENROUTER_MODEL_AGENTIC="z-ai/glm-5.3-flash",
        NVIDIA_MODEL="nvidia/nemotron-3.5-super-vl-120b-a12b",
        NVIDIA_KIMI_MODEL="moonshotai/kimi-k3.1-pro")


# ── Classification ───────────────────────────────────────────────────

def test_fast_tasks_stay_fast():
    assert classify_task("Яка ціна Lululemon?") == "fast"
    assert classify_task("Перевір ціну SAITA") == "fast"  # one tool
    assert classify_task("привіт") == "fast"
    assert classify_task("Запиши нотатку про спліт KANESO") == "fast"


def test_commands_never_go_analytical():
    assert classify_task("журнал запусків") == "fast"
    assert classify_task("журнал запусків 3") == "fast"
    assert classify_task("пропозиції") == "fast"
    assert classify_task("відсів: Airbnb (ABNB)") == "fast"
    assert classify_task("поправка: ціни тільки з датою") == "fast"
    assert classify_task("/prices") == "fast"


def test_analytical_examples_from_her_practice():
    cases = [
        "Перевір вкладку «Відсів агента», чи є там дублікати і чи порядок",
        "Зроби розбір компанії KANESO за фінансовими даними з висновком",
        "Порівняй CAR MATE і NANSIN, хто кращий кандидат",
        "Перевір, чи справджується теза позиції Hello Group",
        "Проаналізуй журнал запусків, які помилки повторюються",
        "Підготуй пропозиції покращень для себе",
        "Підсумуй цей документ синтезом, головні факти",
        "Оціни компанію Adobe, чи варто купувати",
    ]
    for text in cases:
        assert classify_task(text) == "analytical", text


def test_batch_sheet_work_and_checkpoint_are_analytical():
    # The 21 Dec batch that hit the 12-round fast limit.
    assert classify_task(
        "Заповнюй пропуски у вкладці Відсів агента партіями, "
        "перші десять японських рядків") == "analytical"
    assert classify_task(
        "Продовжуй з чекпоінта і заверши решту задачі") == "analytical"


def test_long_task_is_analytical_and_speed_word_overrides():
    assert classify_task("зроби " + "дуже докладно " * 80) == "analytical"
    assert classify_task("Проаналізуй швидко, одним рядком") == "fast"


# ── Lane order ───────────────────────────────────────────────────────

def test_lane_order_by_task_type():
    with _keys():
        assert [l["kind"] for l in lanes_for("fast")] == [
            "glm", "nemotron", "kimi"]
        assert [l["kind"] for l in lanes_for("analytical")] == [
            "glm", "nemotron", "kimi"]
        kimi = lanes_for("analytical")[-1]
        assert kimi["model"] == "moonshotai/kimi-k3.1-pro"
        assert kimi["timeout"] == 60  # last resort only, never 180
        assert lanes_for("analytical")[0]["timeout"] == 180
        assert lanes_for("fast")[0]["timeout"] == 90


# ── End to end through the runner (mocked clients) ───────────────────

def _run(text, clients):
    with _keys(), patch(
            "core.runner._client_for",
            side_effect=lambda lane: clients[lane["kind"]]), patch(
            "core.runner.record_run") as rec:
        answer, provider = run_conversation(
            [{"role": "user", "content": text}], channel="telegram")
    (entry,) = rec.call_args.args
    return answer, provider, entry


def test_fast_task_goes_to_glm():
    clients = {"glm": _client(_msg("Ціна 90.50.")),
               "nemotron": _client(_msg("не мала викликатися")),
               "kimi": _client(_msg("не мала викликатися"))}
    answer, provider, entry = _run("Яка ціна Lululemon?", clients)
    assert answer == "Ціна 90.50."
    assert "glm" in provider.lower()
    assert entry["route"] == "fast"
    clients["nemotron"].chat.completions.create.assert_not_called()


def test_analytical_task_goes_to_glm_first():
    clients = {"glm": _client(_msg("Дублікатів нема, порядок є.")),
               "nemotron": _client(_msg("не мала викликатися")),
               "kimi": _client(_msg("не мала викликатися"))}
    answer, provider, entry = _run(
        "Перевір вкладку, чи є дублікати і чи порядок", clients)
    assert answer == "Дублікатів нема, порядок є."
    assert "glm" in provider.lower()
    assert entry["route"] == "analytical"
    assert entry["fallback"] is False
    clients["nemotron"].chat.completions.create.assert_not_called()
    clients["kimi"].chat.completions.create.assert_not_called()
    kwargs = clients["glm"].chat.completions.create.call_args.kwargs
    assert kwargs.get("tools")


def test_glm_failure_falls_back_to_nemotron():
    clients = {"glm": _failing_client(Exception("429 rate limit")),
               "nemotron": _client(_msg("Відповідь Nemotron.")),
               "kimi": _client(_msg("не мала викликатися"))}
    answer, provider, entry = _run(
        "Порівняй CAR MATE і NANSIN", clients)
    assert answer == "Відповідь Nemotron."
    assert provider == "NVIDIA/Nemotron"
    assert entry["route"] == "analytical"
    assert entry["fallback"] is True
    assert any("429" in e for e in entry["errors"])


def test_glm_empty_answer_falls_back_to_nemotron():
    clients = {"glm": _client(_msg(content="EMPTY")),
               "nemotron": _client(_msg("Відповідь Nemotron.")),
               "kimi": _client(_msg("не мала викликатися"))}
    answer, provider, entry = _run(
        "Проаналізуй журнал запусків і повторні помилки", clients)
    assert answer == "Відповідь Nemotron."
    assert entry["fallback"] is True


def test_command_reaching_runner_stays_on_glm():
    clients = {"glm": _client(_msg("Журнал: ...")),
               "nemotron": _client(_msg("не мала викликатися")),
               "kimi": _client(_msg("не мала викликатися"))}
    _answer, _provider, entry = _run("журнал запусків", clients)
    assert entry["route"] == "fast"
    clients["nemotron"].chat.completions.create.assert_not_called()
