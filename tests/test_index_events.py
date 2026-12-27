from datetime import date
from core.index_events import parse_extracted, merge_new, weekly_check

SAMPLE = '''[{"index":"Nasdaq-100","company":"Anthropic","ticker":"ANT",
"action":"addition","announcement_date":"2026-12-11",
"effective_date":"2026-12-21","forced_buying":"","source":"https://example.com"},
{"index":"S&P 500","company":"Bad","ticker":"","action":"addition",
"announcement_date":"2026-12-04","effective_date":"2026-12-21","source":"x"}]'''

def test_parse_only_complete_public_rows():
    rows = parse_extracted(SAMPLE)
    assert len(rows) == 1 and rows[0]["ticker"] == "ANT"

def test_merge_dedupes_and_skips_past():
    rows = parse_extracted(SAMPLE)
    existing, added = merge_new([], rows, date(2026, 12, 14))
    assert len(added) == 1
    existing, added = merge_new(existing, rows, date(2026, 12, 14))
    assert added == []
    _e, added = merge_new([], rows, date(2026, 12, 22))
    assert added == []

def test_weekly_check_only_monday():
    assert weekly_check(date(2026, 12, 22)) == ""  # Tuesday


def test_kind_direct_migration_unknown():
    sample = """[
    {"index":"S&P 500","company":"Direct Co","ticker":"DIR","action":"addition","kind":"direct","announcement_date":"2027-01-04","effective_date":"2027-01-11","source":"x"},
    {"index":"S&P 500","company":"Mig Co","ticker":"MIG","action":"addition","kind":"migration","announcement_date":"2027-01-04","effective_date":"2027-01-11","source":"x"},
    {"index":"S&P 500","company":"Odd Co","ticker":"ODD","action":"deletion","kind":"guess","announcement_date":"2027-01-04","effective_date":"2027-01-11","source":"x"}]"""
    rows = parse_extracted(sample)
    assert [r["kind"] for r in rows] == ["direct", "migration", "unknown"]
