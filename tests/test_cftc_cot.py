from datetime import date

import pytest

from core.cftc_cot import parse_cot_rows


def _row(d, oi, nc_long, nc_short, comm_long=100, comm_short=200, code="13874A"):
    return {
        "cftc_contract_market_code": code,
        "report_date_as_yyyy_mm_dd": d,
        "open_interest_all": str(oi),
        "noncomm_positions_long_all": str(nc_long),
        "noncomm_positions_short_all": str(nc_short),
        "comm_positions_long_all": str(comm_long),
        "comm_positions_short_all": str(comm_short),
    }


def test_net_change_and_pct_computed_in_code():
    rows = [_row("2026-12-22T00:00:00.000", 2_000_000, 300_000, 410_000),
            _row("2026-12-15T00:00:00.000", 1_900_000, 320_000, 400_000)]
    out = parse_cot_rows("sp500", rows, today=date(2026, 12, 29))
    assert out["noncommercial_net_contracts"] == -110_000
    assert out["noncommercial_net_change_vs_prev"] == -30_000
    assert out["noncommercial_net_pct_of_open_interest"] == -5.5
    assert out["report_date"] == "2026-12-22"
    assert out["warnings"] == []


def test_stale_report_warns():
    rows = [_row("2026-12-01", 1000, 100, 50)]
    out = parse_cot_rows("sp500", rows, today=date(2026, 12, 29))
    assert any("28 днів" in w for w in out["warnings"])
    assert out["noncommercial_net_change_vs_prev"] is None


def test_wrong_contract_rejected():
    with pytest.raises(ValueError, match="чужий контракт"):
        parse_cot_rows("sp500", [_row("2026-12-22", 1000, 1, 2, code="088691")])


def test_empty_rows_rejected():
    with pytest.raises(ValueError, match="жодного рядка"):
        parse_cot_rows("sp500", [])
