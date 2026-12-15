from unittest.mock import patch
from core.chat_tools import _run, TOOLS

def test_tools_defined():
    assert {t["function"]["name"] for t in TOOLS} == {
        "check_prices", "record_screening_result", "add_correction"}

def test_record_result():
    with patch("core.sheet_results.append_rows", return_value=(True, "ok")) as ap:
        out = _run("record_screening_result",
                   {"company": "Sigma Lithium", "ticker": "SGML", "verdict": "відмова"})
    assert ap.called and "Sigma Lithium" in out

def test_unknown_tool():
    assert "Невідомий" in _run("nope", {})
