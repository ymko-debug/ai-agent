"""NCAV blocks belong in their country section, with labels the
price-watch parser reads. Layout mirrors the real tab on 16 Dec 2026:
intro rows, two Japan blocks wrongly at the top, США, КИТАЙ, legend."""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from core.sheet_results import (_find_block, _insertion_row, _section_range,
                                _fix_block_labels, _section_for_ticker)
from core.sheet_thresholds import parse_ncav_rows

ROWS = [
 ["Порівняння кандидатів — як рахував Баффет на старті"],
 ["Метод Грема: купувати дешевше за чисті оборотні активи."],
 ["Баланс на 30 вересня 2026."],
 ["APPLE INTERNATIONAL CO.,LTD. (2788.T)"],
 ["Ціна / NCAV", "0.560", "проходить"],
 ["Межа купівлі (2/3 NCAV)", "425.11"],
 [],
 ["ECHO TRADING CO.,LTD. (7427.T)"],
 ["Ціна / NCAV", "0.487", "проходить"],
 ["Межа купівлі (2/3 NCAV)", "1075.40"],
 [],
 ["США"],
 ["Matrix (MTRX)"],
 ["Ціна / NCAV", "45,122", "не проходить"],
 [],
 ["КИТАЙ"],
 ["Hello Group (MOMO)"],
 ["Ціна / NCAV", "0,530", "проходить фільтр"],
 [],
 ["ЛЕГЕНДА — кольори для ціни / NCAV"],
 ["Зелений — дешевше за ціну"],
]

def test_section_for_ticker():
    assert _section_for_ticker("2788.T") == "ЯПОНІЯ"
    assert _section_for_ticker("MTRX") == "США"

def test_find_misplaced_blocks():
    assert _find_block(ROWS, "APPLE INTERNATIONAL") == (3, 6)
    assert _find_block(ROWS, "ECHO TRADING") == (7, 10)
    assert _find_block(ROWS, "SAITA") is None

def test_japan_section_absent_inserts_before_legend():
    assert _section_range(ROWS, "ЯПОНІЯ") is None
    assert ROWS[_insertion_row(ROWS, "ЯПОНІЯ")][0].startswith("ЛЕГЕНДА")

def test_existing_section_insertion_after_last_block():
    at = _insertion_row(ROWS, "КИТАЙ")
    assert ROWS[at][0].startswith("ЛЕГЕНДА")  # blank row 18, legend 19
    assert at == 19

def test_label_fix_makes_block_visible_to_price_watch():
    block = _fix_block_labels(ROWS[3:6], "2788.T")
    assert block[2][0] == "Макс. ціна за Гремом (2/3 NCAV), ¥"
    entries = parse_ncav_rows(block)
    assert len(entries) == 1
    assert entries[0]["symbol"] == "2788.T"
    assert entries[0]["currency"] == "JPY"
    assert abs(entries[0]["buy_price"] - 425.11) < 0.01

def test_old_label_was_invisible_to_price_watch():
    assert parse_ncav_rows(ROWS[3:6]) == []
