"""Total liabilities fallback: fake payload, no network.

Merck (21 Dec 2026) never tags us-gaap Liabilities — only Assets
and equity — so NCAV came back "no data". Universal derivation,
same period end only: current + noncurrent, else assets - equity.
"""
from unittest.mock import patch, MagicMock
from core import financials

def _u(vals, unit="USD"):
    return {"units": {unit: vals}}

def _bal(v, end="2026-09-30"):
    return [{"val": v, "end": end, "form": "10-Q", "filed": "2026-11-04"}]

def _payload(extra):
    facts = {
        "AssetsCurrent": _u(_bal(38_941_000_000)),
        "Assets": _u(_bal(132_773_000_000)),
        "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest":
            _u(_bal(44_946_000_000)),
    }
    facts.update(extra)
    return {"facts": {"us-gaap": facts, "dei": {
        "EntityCommonStockSharesOutstanding":
            _u(_bal(2_465_000_000), "shares")}}}

def _run(payload):
    def fake_get(url, **kw):
        r = MagicMock()
        if "company_tickers" in url:
            r.json.return_value = {"0": {"cik_str": 310158, "ticker": "MRK"}}
        elif "yahoo" in url:
            r.json.return_value = {"chart": {"result": [
                {"meta": {"regularMarketPrice": 136.02,
                          "currency": "USD"}}]}}
        else:
            r.json.return_value = payload
        return r
    with patch.object(financials.requests, "get", side_effect=fake_get):
        return financials.company_financials("MRK")

def test_assets_minus_equity_when_liabilities_tag_missing():
    out = _run(_payload({}))
    # 132773000000 - 44946000000 = 87827000000, formula shown
    assert "87827000000" in out
    assert "усі активи - власний капітал" in out
    assert "NCAV від'ємний" in out

def test_current_plus_noncurrent_preferred():
    out = _run(_payload({
        "LiabilitiesCurrent": _u(_bal(28_801_000_000)),
        "LiabilitiesNoncurrent": _u(_bal(59_026_000_000)),
    }))
    assert "87827000000" in out
    assert "поточні + непоточні" in out

def test_mismatched_period_ends_stay_missing():
    p = _payload({})
    p["facts"]["us-gaap"][
        "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"
    ] = _u(_bal(44_946_000_000, end="2026-06-30"))
    out = _run(p)
    assert "87827000000" not in out
    assert "Чогось бракує для NCAV" in out

def test_direct_tag_unchanged_no_note():
    out = _run(_payload({"Liabilities": _u(_bal(87_827_000_000))}))
    assert "87827000000" in out
    assert "тег Liabilities відсутній" not in out
