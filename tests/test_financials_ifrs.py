"""SEC IFRS (20-F foreign issuers): fake payload, no network."""
from unittest.mock import patch, MagicMock
from core import financials

def _u(vals, unit="EUR"):
    return {"units": {unit: vals}}

def _payload():
    years = [(f"{y}-01-01", f"{y}-12-31") for y in range(2021, 2026)]
    def dur(vals):
        return [{"val": v, "start": s, "end": e, "form": "20-F",
                 "filed": "2026-02-10"} for v, (s, e) in zip(vals, years)]
    bal = lambda v: [{"val": v, "end": "2025-12-31", "form": "20-F",
                      "filed": "2026-02-10"}]
    return {"facts": {"ifrs-full": {
        "CurrentAssets": _u(bal(10_496_000_000)),
        "Liabilities": _u(bal(6_686_000_000)),
        "Revenue": _u(dur([11e9, 12e9, 13e9, 15e9, 17_186_000_000])),
        "ProfitLoss": _u(dur([0, 1e9, 1e9, 2e9, 2_212_000_000])),
        "CashFlowsFromUsedInOperatingActivities":
            _u(dur([1e9, 1e9, 2e9, 2e9, 2_933_000_000])),
        "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities":
            _u(dur([5e7] * 4 + [61_000_000])),
    }, "dei": {"EntityCommonStockSharesOutstanding":
               _u(bal(205_832_527), "shares")}}}

def _run(payload, price_ccy="USD"):
    def fake_get(url, **kw):
        r = MagicMock()
        if "company_tickers" in url:
            r.json.return_value = {"0": {"cik_str": 1639920, "ticker": "SPOT"}}
        elif "yahoo" in url:
            r.json.return_value = {"chart": {"result": [
                {"meta": {"regularMarketPrice": 598.79,
                          "currency": price_ccy}}]}}
        else:
            r.json.return_value = payload
        return r
    with patch.object(financials.requests, "get", side_effect=fake_get):
        return financials.company_financials("SPOT")

def test_ifrs_annual_balance_currency_and_warning():
    out = _run(_payload())
    assert "10496000000" in out and "6686000000" in out
    assert "валюта балансу EUR" in out
    assert "тільки річні (20-F)" in out
    assert "205832527" in out
    assert "2212000000" in out and "17186000000" in out
    # FCF = 2933000000 - 61000000, formula shown
    assert "2872000000" in out
    # EUR balance vs USD price: ratio must not be computed
    assert "Ціна/NCAV НЕ рахую" in out

def test_ifrs_liabilities_current_plus_noncurrent():
    p = _payload()
    del p["facts"]["ifrs-full"]["Liabilities"]
    bal = lambda v: [{"val": v, "end": "2025-12-31", "form": "20-F",
                      "filed": "2026-02-10"}]
    p["facts"]["ifrs-full"]["CurrentLiabilities"] = _u(bal(6_085_000_000))
    p["facts"]["ifrs-full"]["NoncurrentLiabilities"] = _u(bal(601_000_000))
    out = _run(p)
    assert "6686000000" in out

def test_us_gaap_still_wins_when_present():
    p = _payload()
    p["facts"]["us-gaap"] = {
        "AssetsCurrent": _u([{"val": 111, "end": "2025-12-31",
                              "form": "10-K", "filed": "2026-02-10"}], "USD"),
        "Liabilities": _u([{"val": 55, "end": "2025-12-31",
                            "form": "10-K", "filed": "2026-02-10"}], "USD")}
    out = _run(p)
    assert "оборотні активи 111" in out
    assert "тільки річні" not in out
