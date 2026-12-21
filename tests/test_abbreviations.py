"""Abbreviation notes: expansion + plain explanation, only present ones."""
from core.abbreviations import append_notes, found_in, notes_for
from core.company_case import build_case_block

CASE = {"company": "Adobe", "ticker": "ADBE", "price": 205.09,
        "price_date": "2026-12-18", "ocf_m": 10031, "capex_m": 179,
        "dcf_value": 320.46, "verdict": "Купувати",
        "sources": "SEC EDGAR, Yahoo 2026-12-18"}


def test_notes_only_present_abbreviations():
    out = append_notes("FCF після SBC = FCF - SBC, NCAV від'ємний")
    assert "Нотатки (скорочення" in out
    assert "FCF (Free Cash Flow" in out
    assert "SBC (Share-Based Compensation" in out
    assert "оплата акціями" in out
    assert "NCAV (Net Current Asset Value" in out
    assert "P/E" not in out and "EBITDA" not in out


def test_no_abbreviation_no_notes():
    assert notes_for("ціна зросла, прибуток є") == ""
    assert append_notes("ціна зросла") == "ціна зросла"


def test_pe_and_forms_found():
    assert found_in("P/E 15, форма 20-F, квартали 6-K") == ["P/E", "20-F", "6-K"]


def test_case_block_notes_column_and_glossary_rows():
    block, err = build_case_block(CASE, start_row=101)
    assert err == ""
    by_label = {r[0]: r for r in block if r[0]}
    assert "OCF (Operating Cash Flow" in by_label["Операційний потік OCF, млн"][2]
    assert "capex (Capital Expenditures" in by_label["Capex, млн"][2]
    fcf_note = by_label["Вільний потік FCF, млн"][2]
    assert "10031 − 179 = 9852" in fcf_note
    assert "FCF (Free Cash Flow" in fcf_note
    assert "DCF (Discounted Cash Flow" in by_label["Цінність DCF на акцію, $"][2]
    # glossary rows for abbreviations anywhere in the block, incl. sources
    for abbr in ("FCF", "OCF", "capex", "DCF", "SEC", "EDGAR"):
        assert f"Нотатка: {abbr}" in by_label, abbr
    assert block[-1] == ["", "", ""]
