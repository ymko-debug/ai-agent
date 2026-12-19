"""Background must not repeat closed proposals in other words and
must write plainly. Case 19.12.2026: three technical proposals about
sheet cache / edit range, already closed by 830a567 another way."""
import json
from unittest.mock import MagicMock

import core.background as bg
from tests.test_background import FakeMemory, _run, _seed_marker


def test_closed_cache_topic_dropped_in_plain_words():
    repeat = ("Читання таблиці може показувати застарілий кеш, "
              "треба заборонити кешування відповідей.")
    assert bg._filter_model_proposals([repeat], []) == []


def test_closed_range_topic_dropped_in_plain_words():
    repeat = ("Перевірка після запису охоплює лише діапазон, який "
              "редагували, а треба перечитувати всю вкладку.")
    assert bg._filter_model_proposals([repeat], []) == []


def test_technical_language_dropped_not_sent():
    tech = ("Додати Cache-Control: no-cache і trust_env=False "
            "у core.sheet_results.read_rows.")
    assert bg._plain_proposal(tech) is None
    assert bg._filter_model_proposals([tech], []) == []


def test_similar_to_note_or_shelf_dropped():
    known = ["Підняти урок про порожні відповіді моделі в код "
             "із окремим тестом."]
    repeat = ("Підняти урок про порожні відповіді моделі в код "
              "із тестом, щоб не губився.")
    assert bg._filter_model_proposals([repeat], known) == []


def test_new_plain_proposal_passes_one_paragraph():
    text = ("Раз на тиждень показувати компанії, які найближче "
            "до межі купівлі.\nТак легше бачити, що перевіряти першим.")
    out = bg._filter_model_proposals([text], [])
    assert len(out) == 1
    assert "\n" not in out[0]
    assert "межі купівлі" in out[0]


def test_long_proposal_cut_to_short_paragraph():
    text = ("Коротка думка про порядок перевірки компаній. "
            + "Дуже довге пояснення без кінця " * 30)
    out = bg._plain_proposal(text)
    assert out is not None
    assert len(out) <= bg.MAX_PROPOSAL_CHARS
    assert out.endswith(".")


def test_run_drops_repeat_and_technical_keeps_plain_new():
    mem = FakeMemory()
    _seed_marker(mem, [])
    mem.update("notes", "lesson", "нова нотатка для фону")
    model = MagicMock(return_value=(
        "- Читання таблиці може показувати застарілий кеш, "
        "треба заборонити кешування.\n"
        "- Додати trust_env=False у read_rows.\n"
        "- Раз на тиждень показувати компанії найближче до межі "
        "купівлі, щоб було видно, що перевіряти першим.", "NVIDIA"))
    result, mocks = _run(mem, sheet_rows=[], model=model)
    assert len(result["proposals"]) == 1
    assert "межі купівлі" in result["proposals"][0]
    sent_text = mocks["send"].call_args.args[1]
    assert "кеш" not in sent_text
    assert "trust_env" not in sent_text
    # model was told what is already closed
    material = model.call_args.args[0][1]["content"]
    assert "Вже закрито, не пропонувати знову" in material


def test_run_all_repeats_means_silence():
    mem = FakeMemory()
    _seed_marker(mem, [])
    mem.update("notes", "lesson", "нова нотатка для фону")
    mem.update("proposals", "20261218000000000000-0", json.dumps(
        {"date": "18.12.2026",
         "text": "Показувати компанії найближче до межі купівлі."}))
    model = MagicMock(return_value=(
        "- Показувати компанії, які найближче до межі купівлі, "
        "щоб бачити порядок перевірки.", "NVIDIA"))
    result, mocks = _run(mem, sheet_rows=[], model=model)
    assert result["proposals"] == []
    mocks["send"].assert_not_called()
