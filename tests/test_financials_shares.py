"""Shares-outstanding fallback tags: fake SEC payload, no network.

Coinbase case (21 Dec 2026): no dei EntityCommonStockSharesOutstanding
in companyfacts (Class A/B cover counts are dimensional), total sits in
us-gaap CommonStockSharesOutstanding. Tags must never be summed — dei,
Outstanding and Issued describe the same shares.
"""
from unittest.mock import patch, MagicMock
from core import financials


def _fact(val, end="2026-09-30", form="10-Q", filed="2026-10-29", start=None):
    d = {"val": val, "end": end, "form": form, "filed": filed}
    if start:
        d["start"] = start
    return d


def _payload(gaap_extra=None, dei=None):
    def u(vals, unit="USD"):
        return {"units": {unit: vals}}
    gaap = {
        "AssetsCurrent": u([_fact(17_640_000_000)]),
        "Liabilities": u([_fact(13_450_000_000)]),
        "NetIncomeLoss": u([_fact(1_260_000_000, start="2025-01-01",
                                  end="2025-12-31", form="10-K")]),
        "WeightedAverageNumberOfSharesOutstandingBasic":
            u([_fact(263_788_000, start="2026-07-01")], "shares"),
    }
    gaap.update(gaap_extra or {})
    facts = {"us-gaap": gaap}
    if dei is not None:
        facts["dei"] = dei
    return {"facts": facts}


def _shares_u(vals):
    return {"units": {"shares": vals}}


def _run(payload):
    def fake_get(url, **kw):
        r = MagicMock()
        if "company_tickers" in url:
            r.json.return_value = {"0": {"cik_str": 1679788, "ticker": "COIN"}}
        elif "yahoo" in url:
            r.json.return_value = {"chart": {"result": [
                {"meta": {"regularMarketPrice": 93.67, "currency": "USD"}}]}}
        else:
            r.json.return_value = payload
        return r
    with patch.object(financials.requests, "get", side_effect=fake_get):
        return financials.company_financials("COIN")


def test_coinbase_fallback_to_us_gaap_outstanding():
    out = _run(_payload({
        "CommonStockSharesOutstanding": _shares_u([_fact(264_756_000)]),
        "CommonStockSharesIssued": _shares_u([_fact(264_756_000)]),
    }))
    assert "акцій 264756000" in out
    assert "us-gaap:CommonStockSharesOutstanding" in out
    assert "дата 2026-09-30" in out
    # NCAV/share now computable: (17.64-13.45)bn / 264.756m = 15.83
    assert "NCAV на акцію = 15.83" in out


def test_dei_wins_and_tags_never_summed():
    out = _run(_payload(
        {"CommonStockSharesOutstanding": _shares_u([_fact(264_756_000)])},
        dei={"EntityCommonStockSharesOutstanding":
             _shares_u([_fact(265_100_000, end="2026-10-24")])}))
    assert "акцій 265100000" in out
    assert "dei:EntityCommonStockSharesOutstanding" in out
    assert "529856000" not in out  # dei + us-gaap would double-count


def test_issued_minus_treasury_same_period():
    out = _run(_payload({
        "CommonStockSharesIssued": _shares_u([_fact(270_000_000)]),
        "TreasuryStockShares": _shares_u([_fact(5_000_000)]),
    }))
    assert "акцій 265000000" in out
    assert "CommonStockSharesIssued-TreasuryStockShares" in out


def test_weighted_average_never_used():
    out = _run(_payload())
    assert "акцій None" in out
    assert "263788000" not in out
    assert "Чогось бракує для NCAV" in out
