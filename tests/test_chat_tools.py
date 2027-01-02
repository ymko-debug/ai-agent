from unittest.mock import patch
from core.chat_tools import _run, _extra_body, TOOLS

def test_tools_defined():
    assert {t["function"]["name"] for t in TOOLS} == {
        "check_prices", "record_screening_result", "add_correction", "web_search", "company_financials", "europe_financials", "price_history", "cftc_positioning", "list_memory", "write_note", "read_notes", "delete_memory", "read_screening_sheet", "write_skill", "read_skill", "screen_companies", "screen_us_companies", "screen_taiwan_companies", "screen_special_situations", "screen_events", "scan_event_calendar", "record_special_situation", "check_special_spreads", "record_ncav_candidate", "record_company_case", "read_own_code", "edit_sheet", "create_sheet_tab", "move_ncav_block", "run_in_sandbox", "edgar_filings", "edgar_insider", "edgar_search", "fred_macro", "fetch_url", "edgar_read", "earnings_calendar"}

def test_record_result():
    with patch("core.sheet_results.append_rows", return_value=(True, "ok")) as ap:
        out = _run("record_screening_result",
                   {"company": "Sigma Lithium", "ticker": "SGML", "verdict": "відмова"})
    assert ap.called and "Sigma Lithium" in out

def test_unknown_tool():
    assert "Невідомий" in _run("nope", {})

def test_glm_chat_uses_low_reasoning_effort():
    assert _extra_body("z-ai/glm-5.3-flash") == {"reasoning": {"effort": "low"}}
    assert _extra_body("google/gemini-3-flash-preview") == {}
