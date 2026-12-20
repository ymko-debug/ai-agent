"""Cash-flow extension: fake SEC payload, no network."""
from unittest.mock import patch, MagicMock
from core import financials


def _fact(val, start=None, end="2026-11-27", form="10-K", filed="2027-01-15"):
    d = {"val": val, "end": end, "form": form, "filed": filed}
    if start:
        d["start"] = start
    return d


def _payload():
    def u(vals):
        return {"units": {"USD": vals}}
    return {"facts": {"us-gaap": {
        "AssetsCurrent": u([_fact(9_000_000_000, end="2026-08-28", form="10-Q", filed="2026-09-15"),
                            _fact(10_000_000_000)]),
        "Liabilities": u([_fact(18_000_000_000)]),
        "NetIncomeLoss": u([_fact(1_000_000_000, "2026-08-29", "2026-11-27"),
                            _fact(5_400_000_000, "2025-11-29")]),
        "EarningsPerShareDiluted": u([_fact(13.47, "2025-11-29")]),
        "RevenueFromContractWithCustomerExcludingAssessedTax":
            u([_fact(26_600_000_000, "2025-11-29")]),
        "NetCashProvidedByUsedInOperatingActivities":
            u([_fact(2_000_000_000, "2026-08-29", "2026-11-27"),
               _fact(9_000_000_000, "2025-11-29")]),
        "PaymentsToAcquirePropertyPlantAndEquipment":
            u([_fact(1_700_000_000, "2025-11-29")]),
    }, "dei": {"EntityCommonStockSharesOutstanding":
               {"units": {"shares": [_fact(389_200_000)]}}}}}


def _run(payload):
    def fake_get(url, **kw):
        r = MagicMock()
        if "company_tickers" in url:
            r.json.return_value = {"0": {"cik_str": 796343, "ticker": "ADBE"}}
        elif "yahoo" in url:
            r.json.return_value = {"chart": {"result": [
                {"meta": {"regularMarketPrice": 205.09, "currency": "USD"}}]}}
        else:
            r.json.return_value = payload
        return r
    with patch.object(financials.requests, "get", side_effect=fake_get):
        return financials.company_financials("ADBE")


def test_fresh_balance_and_filed_date():
    out = _run(_payload())
    assert "період 2026-11-27" in out and "подано 2027-01-15" in out


def test_annual_cash_flow_and_fcf_formula():
    out = _run(_payload())
    assert "операційний (OCF) 9000000000" in out  # annual, not quarter
    assert "FCF = OCF - capex = 7300000000" in out
    assert "2025-11-29..2026-11-27" in out


def test_revenue_and_annual_net_income():
    out = _run(_payload())
    assert "Виручка 26600000000" in out
    assert "Чистий прибуток 5400000000" in out


def test_missing_cash_flow_is_honest():
    p = _payload()
    del p["facts"]["us-gaap"]["NetCashProvidedByUsedInOperatingActivities"]
    out = _run(p)
    assert "нема даних у джерелі, FCF не рахую" in out
