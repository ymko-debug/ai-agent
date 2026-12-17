"""Eight real failure cases (Dec 2026) as regression tests.

Each test names the incident it guards. They were written before the
runner package and must keep passing after it.
"""
import os
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from core.chat_tools import _require_answer, _run_inner, execute_text_tool_calls


# 1. EMPTY: empty / literal EMPTY is a failure, never an answer.
def test_1_empty_answer_is_failure():
    for bad in ("", "   ", "EMPTY", None):
        with pytest.raises(ValueError):
            _require_answer(bad)


# 2. Text tool calls: executed for real once, markup stripped;
#    an invented tool name is never executed.
def test_2_text_call_executed_and_invented_tool_ignored():
    text = ("Готово.<tool_call>record_screening_result<arg_key>company</arg_key>"
            "<arg_value>Airbnb</arg_value><arg_key>verdict</arg_key>"
            "<arg_value>спостерігати</arg_value></tool_call>"
            "<tool_call>delete_everything<arg_key>x</arg_key>"
            "<arg_value>1</arg_value></tool_call>")
    with patch("core.chat_tools._run", return_value="ok") as run:
        clean, executed = execute_text_tool_calls(text)
    assert executed == ["record_screening_result"]
    assert run.call_count == 1
    assert "tool_call" not in clean


# 3. Write with unchanged row count must not report success.
def test_3_write_without_row_change_not_confirmed():
    rows = "Дата | Компанія\n2026-12-15 | Airbnb"
    with patch("core.sheet_results.read_rows", return_value=(True, rows)), \
         patch("core.sheet_results.append_rows", return_value=(True, "ok")):
        out = _run_inner("record_screening_result",
                         {"company": "Airbnb", "verdict": "спостерігати"})
    assert "НЕ підтвердився" in out
    assert "Записано і перевірено" not in out


# 4. Screener rows without expected fields: raw fields returned,
#    never empty {}; empty result not presented as "nobody found"
#    without showing what came back.
def test_4_screener_returns_raw_fields():
    payload = {"data": [{"filerName": "APPLE INTERNATIONAL",
                         "name_en": "Apple International",
                         "net-cash-ratio": 1.77, "sec_code": "27880"}]}
    resp = MagicMock(status_code=200)
    resp.json.return_value = payload
    with patch.dict(os.environ, {"EDINETDB_API_KEY": "test"}), \
         patch("requests.get", return_value=resp):
        out = _run_inner("screen_companies", {"min_ratio": 1.0})
    assert "APPLE INTERNATIONAL" in out
    assert "1.77" in out
    assert out.strip() != "{}"


def test_4b_screener_empty_shows_raw_response():
    resp = MagicMock(status_code=200)
    resp.json.return_value = {"data": [], "note": "no rows"}
    with patch.dict(os.environ, {"EDINETDB_API_KEY": "test"}), \
         patch("requests.get", return_value=resp):
        out = _run_inner("screen_companies", {"min_ratio": 9.9})
    assert "no rows" in out


# 5. Stale balance (>120 days): loud warning, NCAV not as current.
def test_5_stale_balance_warns_loudly():
    from core import financials
    old = {"current_assets": 1000, "total_liabilities": 100, "shares": 10,
           "net_income": 5, "eps": 0.5, "period": "2025-01-01",
           "balance_currency": "USD", "form": "10-K", "source": "SEC"}
    with patch.object(financials, "_price", return_value=(10.0, "USD")), \
         patch.object(financials, "_sec", return_value=old):
        out = financials.company_financials("TEST")
    assert "УВАГА: баланс старий" in out


# 6. ADS / currency mismatch: price/NCAV not computed, "нема даних".
def test_6_currency_mismatch_no_ratio():
    from core import financials
    d = {"current_assets": 1000, "total_liabilities": 100, "shares": 10,
         "net_income": 5, "eps": 0.5, "period": "2026-09-30",
         "balance_currency": "CNY", "form": "20-F", "source": "SEC"}
    with patch.object(financials, "_price", return_value=(10.0, "USD")), \
         patch.object(financials, "_sec", return_value=d):
        out = financials.company_financials("MOMO")
    assert "НЕ рахую" in out
    assert "нема даних" in out


def test_6b_20f_ads_no_ratio_even_same_currency():
    from core import financials
    d = {"current_assets": 1000, "total_liabilities": 100, "shares": 10,
         "net_income": 5, "eps": 0.5, "period": "2026-09-30",
         "balance_currency": "USD", "form": "20-F", "source": "SEC"}
    with patch.object(financials, "_price", return_value=(10.0, "USD")), \
         patch.object(financials, "_sec", return_value=d):
        out = financials.company_financials("MOMO")
    assert "НЕ рахую" in out
    assert "ADS" in out


# 7. False deletion: protected shelves and whole user shelf refused,
#    nothing deleted; one exact user key allowed.
def test_7_protected_shelves_refused():
    for ns in ("corrections", "notes", "skills"):
        out = _run_inner("delete_memory", {"namespace": ns})
        assert "захищена" in out
        assert "Нічого не видалено" in out


def test_7b_whole_user_shelf_refused_one_key_allowed():
    out = _run_inner("delete_memory", {"namespace": "user"})
    assert "цілком видаляти не можна" in out
    rows = [{"namespace": "user", "key": "office_secret_code", "value": "x"}]
    with patch("core.db.get_core_memory", return_value=rows), \
         patch("core.memory.delete_core_memory", return_value=True) as dele:
        out = _run_inner("delete_memory",
                         {"namespace": "user", "key": "office_secret_code"})
    assert dele.call_count == 1
    assert "Видалено записів: 1" in out


# 8. Candidate without source, or price without date: refused,
#    number never reaches the sheet.
def test_8_ncav_candidate_without_source_refused():
    args = {"company": "X", "ticker": "1234.T", "price": 100,
            "shares_m": 10, "current_assets_m": 5000,
            "total_liabilities_m": 1000, "source": "",
            "business": "b", "conclusion": "c", "price_date": "2026-12-16"}
    with patch("core.sheet_results.append_ncav_block") as app:
        out = _run_inner("record_ncav_candidate", args)
    app.assert_not_called()
    assert "джерел" in out.lower()


def test_8b_ncav_candidate_without_price_date_refused():
    args = {"company": "X", "ticker": "1234.T", "price": 100,
            "shares_m": 10, "current_assets_m": 5000,
            "total_liabilities_m": 1000, "source": "EDINET DB",
            "business": "b", "conclusion": "c"}
    with patch("core.sheet_results.append_ncav_block") as app:
        out = _run_inner("record_ncav_candidate", args)
    app.assert_not_called()
    assert "дат" in out.lower()
