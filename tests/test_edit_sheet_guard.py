"""Tests for the edit_sheet guard in core/sheet_results.py."""
from core.sheet_results import _validate_edit, _values_match


def test_small_explicit_edit_ok():
    assert _validate_edit("Аркуш1", "B12:D13", [["a", "1", ""], ["b", "2", "x"]]) == ""
    assert _validate_edit("Аркуш1", "B12", [["Макс. ціна за Гремом"]]) == ""


def test_open_ended_or_reversed_range_refused():
    assert _validate_edit("Аркуш1", "B:B", [["a"]])
    assert _validate_edit("Аркуш1", "B12:B", [["a"]])
    assert _validate_edit("Аркуш1", "D13:B12", [["a", "b", "c"], ["d", "e", "f"]])
    assert _validate_edit("Аркуш1!B12", "B12", [["a"]])


def test_oversized_edit_refused():
    assert _validate_edit("Аркуш1", "A1:T11", [["x"] * 20] * 11)  # 220 cells
    assert _validate_edit("Аркуш1", "A1:A51", [["x"]] * 51)      # 51 rows


def test_shape_mismatch_refused():
    assert _validate_edit("Аркуш1", "B12:D12", [["a", "b"]])
    assert _validate_edit("Аркуш1", "B12:B13", [["a"]])


def test_formula_refused():
    assert _validate_edit("Аркуш1", "B12", [["=SUM(A1:A9)"]])
    assert _validate_edit("Аркуш1", "B12", [[" =IMPORTXML(\"x\")"]])


def test_values_match_exact():
    assert _values_match([["a", "1.5"]], [["a", "1.5"]])
    assert _values_match([["a", ""]], [["a"]])          # API trims trailing empties
    assert not _values_match([["a", "1.5"]], [["a", "1.6"]])
    assert not _values_match([["a"]], [])
    assert not _values_match([["a"]], [["a", "extra"]])
