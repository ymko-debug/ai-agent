"""FCF history base: fake SEC payload, no network."""
from unittest.mock import patch, MagicMock
from core import financials


def _fact(val, start, end, filed="2027-01-15"):
    return {"val": val, "start": start, "end": end,
            "form": "10-K", "filed": filed}


def _payload(ocf_vals, capex_vals):
    years = [(f"{y}-01-01", f"{y}-12-31") for y in range(2022, 2027)]
    def u(vals):
        return {"units": {"USD": vals}}
    return {"facts": {"us-gaap": {
        "AssetsCurrent": u([{"val": 10_000_000_000, "end": "2026-12-31",
                             "form": "10-K", "filed": "2027-01-15"}]),
        "Liabilities": u([{"val": 5_000_000_000, "end": "2026-12-31",
                           "form": "10-K", "filed": "2027-01-15"}]),
        "NetCashProvidedByUsedInOperatingActivities":
            u([_fact(v, s, e) for v, (s, e) in zip(ocf_vals, years)]),
        "PaymentsToAcquirePropertyPlantAndEquipment":
            u([_fact(v, s, e) for v, (s, e) in zip(capex_vals, years)]),
    }, "dei": {"EntityCommonStockSharesOutstanding":
               {"units": {"shares": [{"val": 100_000_000,
                                      "end": "2026-12-31", "form": "10-K",
                                      "filed": "2027-01-15"}]}}}}}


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


def test_series_average_and_cautious_is_last_when_peak_capex():
    # FCF: 8,8,8,8,2 (bn) — last year capex peak
    out = _run(_payload([10e9] * 5, [2e9, 2e9, 2e9, 2e9, 8e9]))
    assert "2022: 8000000000" in out and "2026: 2000000000" in out
    assert "Середнє FCF за 5 р." in out and "= 6800000000" in out
    assert "Обережна база = менше з двох = 2000000000" in out
    assert "обидві бази" in out


def test_cautious_is_average_when_last_year_boom():
    # FCF: 2,2,2,2,12 — boom last year must not inflate base
    out = _run(_payload([4e9, 4e9, 4e9, 4e9, 14e9], [2e9] * 5))
    assert "= 4000000000" in out  # average
    assert "Обережна база = менше з двох = 4000000000" in out


def test_duplicate_year_latest_filing_wins_no_double():
    p = _payload([10e9] * 5, [2e9] * 5)
    ocf = p["facts"]["us-gaap"]["NetCashProvidedByUsedInOperatingActivities"]
    ocf["units"]["USD"].append(
        _fact(99e9, "2026-01-01", "2026-12-31", filed="2026-01-01"))
    out = _run(p)
    assert "99000000000" not in out
    assert out.count("2026:") == 1


def test_quarter_not_in_series():
    p = _payload([10e9] * 5, [2e9] * 5)
    ocf = p["facts"]["us-gaap"]["NetCashProvidedByUsedInOperatingActivities"]
    ocf["units"]["USD"].append(_fact(3e9, "2026-10-01", "2026-12-31"))
    out = _run(p)
    assert "2026: 8000000000" in out
