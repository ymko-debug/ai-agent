"""Europe ESEF tool: fake filings.xbrl.org responses, no network."""
from unittest.mock import patch
from core.europe_financials import europe_financials

LEI = "IOG4E947OATN0KJYSD45"


def _fact(concept, value, period, unit="iso4217:EUR", **extra):
    dims = {"concept": concept, "period": period, "unit": unit,
            "entity": f"lei:{LEI}"}
    dims.update(extra)
    return {"value": str(value), "dimensions": dims}  # xBRL-JSON: strings


DOC = {"facts": {str(i): f for i, f in enumerate([
    _fact("ifrs-full:CurrentAssets", 1000, "2025-01-01T00:00:00"),
    _fact("ifrs-full:CurrentLiabilities", 300, "2025-01-01T00:00:00"),
    _fact("ifrs-full:NoncurrentLiabilities", 200, "2025-01-01T00:00:00"),
    _fact("ifrs-full:NumberOfSharesOutstanding", 100,
          "2025-01-01T00:00:00", "xbrli:shares"),
    _fact("ifrs-full:Revenue", 2000, "2024-01-01T00:00:00/2025-01-01T00:00:00"),
    _fact("ifrs-full:ProfitLoss", 250, "2024-01-01T00:00:00/2025-01-01T00:00:00"),
    _fact("ifrs-full:CashFlowsFromUsedInOperatingActivities", 400,
          "2024-01-01T00:00:00/2025-01-01T00:00:00"),
    _fact("ifrs-full:PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",
          -120, "2024-01-01T00:00:00/2025-01-01T00:00:00"),
    # Segment breakdown must not replace the company total.
    _fact("ifrs-full:Revenue", 999, "2024-01-01T00:00:00/2025-01-01T00:00:00",
          **{"ifrs-full:SegmentsAxis": "x:Seg"}),
])}}

ENTITIES = {"data": [{"id": "14", "attributes":
                      {"identifier": LEI, "name": "LVMH MOET HENNESSY"}}]}
FILINGS = {"data": [{"attributes": {
    "period_end": "2024-12-31", "country": "FR",
    "published": "2025-03-25 15:59:51", "json_url": "/x/report.json"}}]}


def _fake_get(url, params=None, timeout=60, **kw):
    if url.endswith("/api/entities"):
        return ENTITIES
    if url.endswith("/filings"):
        return FILINGS
    return DOC


def test_full_case_with_fcf_formula():
    with patch("core.europe_financials._get", side_effect=_fake_get):
        out = europe_financials("LVMH")
    assert "оборотні активи 1000" in out
    assert "300 + 200 = 500" in out          # liabilities formula in numbers
    assert "FCF = OCF - capex = 400 - 120 = 280" in out
    assert "NCAV на акцію = (1000 - 500) / 100 = 5.00 EUR" in out
    assert "2025-03-25" in out and "filings.xbrl.org" in out


def test_missing_capex_is_explicit_never_zero():
    doc = {"facts": {k: v for k, v in DOC["facts"].items()
                     if "PurchaseOf" not in v["dimensions"]["concept"]}}
    def get(url, params=None, timeout=60, **kw):
        return doc if url.endswith("report.json") else _fake_get(url, params, timeout)
    with patch("core.europe_financials._get", side_effect=get):
        out = europe_financials(LEI)
    assert "capex) нема даних" in out and "FCF не рахую" in out


def test_ambiguous_name_lists_candidates():
    many = {"data": [
        {"id": "1", "attributes": {"identifier": "A" * 18 + "11",
                                   "name": "BNP PARIBAS"}},
        {"id": "2", "attributes": {"identifier": "B" * 18 + "22",
                                   "name": "BNP Paribas Fortis"}}]}
    with patch("core.europe_financials._get", return_value=many):
        out = europe_financials("BNP")
    assert "не вгадую" in out and "BNP Paribas Fortis" in out


def test_not_found_names_germany_gap():
    with patch("core.europe_financials._get", return_value={"data": []}):
        out = europe_financials("Siemens")
    assert "не знайшов" in out and "Німеччини" in out
