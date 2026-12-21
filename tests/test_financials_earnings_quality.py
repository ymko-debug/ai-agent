"""Earnings quality + SBC: fake SEC payload, no network."""
from unittest.mock import patch, MagicMock
from core import financials


def _fact(val, start, end, filed="2027-01-15"):
    return {"val": val, "start": start, "end": end,
            "form": "10-K", "filed": filed}


def _payload(sbc_vals=None, ni=5e9):
    years = [(f"{y}-01-01", f"{y}-12-31") for y in range(2022, 2027)]
    def u(vals):
        return {"units": {"USD": vals}}
    gaap = {
        "AssetsCurrent": u([{"val": 10e9, "end": "2026-12-31",
                             "form": "10-K", "filed": "2027-01-15"}]),
        "Assets": u([{"val": 40e9, "end": "2026-12-31",
                      "form": "10-K", "filed": "2027-01-15"}]),
        "Liabilities": u([{"val": 5e9, "end": "2026-12-31",
                           "form": "10-K", "filed": "2027-01-15"}]),
        "NetIncomeLoss": u([_fact(ni, *years[-1])]),
        "NetCashProvidedByUsedInOperatingActivities":
            u([_fact(10e9, s, e) for s, e in years]),
        "PaymentsToAcquirePropertyPlantAndEquipment":
            u([_fact(2e9, s, e) for s, e in years]),
        "CommonStockSharesOutstanding": {"units": {"shares": [
            {"val": 100_000_000, "end": "2025-12-31", "form": "10-K",
             "filed": "2026-01-15"},
            {"val": 105_000_000, "end": "2026-12-31", "form": "10-K",
             "filed": "2027-01-15"}]}},
    }
    if sbc_vals is not None:
        gaap["ShareBasedCompensation"] = u(
            [_fact(v, s, e) for v, (s, e) in zip(sbc_vals, years)])
    return {"facts": {"us-gaap": gaap, "dei": {}}}


def _run(payload):
    def fake_get(url, **kw):
        r = MagicMock()
        if "company_tickers" in url:
            r.json.return_value = {"0": {"cik_str": 1, "ticker": "TEST"}}
        elif "yahoo" in url:
            r.json.return_value = {"chart": {"result": [
                {"meta": {"regularMarketPrice": 50.0, "currency": "USD"}}]}}
        else:
            r.json.return_value = payload
        return r
    with patch.object(financials.requests, "get", side_effect=fake_get):
        return financials.company_financials("TEST")


def test_fcf_after_sbc_both_shown_and_cautious_base():
    # FCF 8bn/yr, SBC 1bn/yr -> FCF after SBC 7bn, base 7bn
    out = _run(_payload([1e9] * 5))
    assert "FCF після SBC = FCF - SBC = 8000000000 - 1000000000 = 7000000000" in out
    assert "обидва FCF" in out
    assert "Обережна база DCF після SBC" in out and "= 7000000000" in out


def test_cash_conversion_accruals_dilution_formulas():
    out = _run(_payload([1e9] * 5))
    assert "OCF / чистий прибуток = 10000000000 / 5000000000 = 2.00" in out
    assert "accruals) = чистий прибуток - OCF = 5000000000 - 10000000000 = -5000000000" in out
    assert "-5000000000 / 40000000000 = -0.125" in out
    assert "+5000000 = +5.00%" in out


def test_missing_sbc_never_zero():
    out = _run(_payload(None))
    assert "нема даних у джерелі" in out and "не бери нуль" in out
    assert "FCF після SBC =" not in out


def test_negative_profit_conversion_not_computed():
    out = _run(_payload([1e9] * 5, ni=-1e9))
    assert "не має сенсу, не рахую" in out
