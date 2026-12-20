from core.answer_format import clean_answer, to_telegram_html
from core.search import shorten_query

ADOBE_314 = ("Глибокий аналіз Adobe (ADBE): блок чудової компанії, менеджмент, "
             "баланс і грошовий потік з останнього звіту, історія ціни за два "
             "роки, дивіденди, розрахунок цінності і межа купівлі із запасом "
             "30 відсотків. Кожну цифру з джерелом і датою. Нічого не записуй "
             "у таблиці, тільки звіт. Якщо чогось не знаєш, скажи прямо.")


def test_long_query_shortened_not_rejected():
    q = shorten_query(ADOBE_314)
    assert 0 < len(q) <= 200
    assert q.startswith("Глибокий аналіз Adobe")
    assert not q.endswith(" ")


def test_short_query_unchanged():
    assert shorten_query("Adobe CEO 2026") == "Adobe CEO 2026"


def test_bold_becomes_real_bold_no_stars():
    out = to_telegram_html("**Adobe нижче межі.** Ціна $205,09")
    assert out == "<b>Adobe нижче межі.</b> Ціна $205,09"
    assert "*" not in out


def test_dashes_and_headings_stripped():
    out = clean_answer("## Висновок\nТекст\n---\nЩе текст")
    assert "---" not in out and "##" not in out
    assert "Висновок" in out


def test_html_escaped():
    assert "&lt;script&gt;" in to_telegram_html("<script> **x**")
