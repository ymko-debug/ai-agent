"""Gate-check ("відсів") command tests — search and LLM mocked, no live calls."""
from unittest.mock import patch

from core import gate_check


def test_parse_companies():
    assert gate_check.parse_companies(
        "відсів: Lululemon (LULU), Adobe (ADBE)") == [
        "Lululemon (LULU)", "Adobe (ADBE)"]
    assert gate_check.parse_companies("Відсів Novo Nordisk (NVO)\nAccenture (ACN)") == [
        "Novo Nordisk (NVO)", "Accenture (ACN)"]
    assert gate_check.parse_companies("відсів") == []
    assert gate_check.parse_companies("привіт, як справи?") is None
    # word inside a sentence is not a command
    assert gate_check.parse_companies("зроби відсів компаній") is None


def test_run_gate_check_uses_search_and_rules():
    captured = {}

    def fake_llm(messages, task_type="general", provider_override=None):
        captured["prompt"] = messages[-1]["content"]
        captured["task_type"] = task_type
        return "таблиця вердиктів", "NVIDIA/Kimi"

    with patch("core.search.search_web",
               return_value="Source: example.com\nPrice $95") as mock_search, \
         patch("core.llm.route_llm", side_effect=fake_llm):
        result = gate_check.run_gate_check(["Lululemon (LULU)", "Adobe (ADBE)"])

    assert mock_search.call_count == 2
    assert result["answer"] == "таблиця вердиктів"
    assert result["search_label"] == "🔍 відсів"
    # her rules are in the prompt
    for needle in ["Збиткові компанії — відмова", "нема даних",
                   "Не давай рекомендацій купувати", "джерело поруч",
                   "зовні бізнесу", "рейтинг"]:
        assert needle in captured["prompt"]


def test_run_gate_check_no_search_is_honest():
    def fake_llm(messages, task_type="general", provider_override=None):
        assert "вебпошук недоступний" in messages[-1]["content"]
        return "відповідь", "NVIDIA/Kimi"

    with patch("core.search.search_web", return_value=None), \
         patch("core.llm.route_llm", side_effect=fake_llm):
        result = gate_check.run_gate_check(["Lululemon (LULU)"])

    assert result["answer"].startswith("⚠️ Вебпошук недоступний")
    assert result["search_label"] == "💭 відсів без пошуку"


def test_run_gate_check_caps_at_ten():
    companies = [f"Company{i}" for i in range(12)]
    with patch("core.search.search_web", return_value="Source: x.com\n1") as s, \
         patch("core.llm.route_llm", return_value=("ok", "NVIDIA/Kimi")):
        result = gate_check.run_gate_check(companies)
    assert s.call_count == 10
    assert result["answer"].startswith("Узяла перші 10 компаній")
