"""EDGAR + FRED primary-source tools: parsing, gates, honest missing."""
import core.edgar_fred as ef


class FakeResp:
    def __init__(self, payload=None, text="", status_code=200):
        self._payload, self.text, self.status_code = payload, text, status_code

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


TICKERS = {"0": {"cik_str": 885245, "ticker": "BKE",
                 "title": "BUCKLE INC"},
           "1": {"cik_str": 1067983, "ticker": "BRK-B",
                 "title": "BERKSHIRE HATHAWAY INC"}}

SUBMISSIONS = {"filings": {"recent": {
    "accessionNumber": ["0000885245-26-000048", "0000885245-26-000045",
                        "0001234567-26-000001"],
    "filingDate": ["2026-12-05", "2026-12-03", "2026-11-20"],
    "reportDate": ["2026-10-31", "", ""],
    "form": ["10-Q", "8-K", "4"],
    "primaryDocument": ["bke-10q.htm", "bke-8k.htm",
                        "xslF345X05/form4.xml"],
    "items": ["", "8.01", ""],
    "primaryDocDescription": ["", "", ""]}}}

FORM4_XML = """<?xml version="1.0"?>
<ownershipDocument>
 <reportingOwner><reportingOwnerId>
  <rptOwnerName>DOE JOHN</rptOwnerName></reportingOwnerId></reportingOwner>
 <nonDerivativeTable><nonDerivativeTransaction>
  <transactionDate><value>2026-11-18</value></transactionDate>
  <transactionCoding><transactionCode>P</transactionCode></transactionCoding>
  <transactionAmounts>
   <transactionShares><value>1000</value></transactionShares>
   <transactionPricePerShare><value>39.50</value></transactionPricePerShare>
   <transactionAcquiredDisposedCode><value>A</value>
   </transactionAcquiredDisposedCode>
  </transactionAmounts>
 </nonDerivativeTransaction></nonDerivativeTable>
</ownershipDocument>"""


def fake_get_factory(calls):
    def fake_get(url, headers=None, params=None, timeout=None):
        calls.append(url)
        if "company_tickers" in url:
            return FakeResp(TICKERS)
        if "submissions" in url:
            return FakeResp(SUBMISSIONS)
        if url.endswith("form4.xml"):
            return FakeResp(text=FORM4_XML)
        if "search-index" in url:
            return FakeResp({"hits": {"total": {"value": 1}, "hits": [{
                "_id": "0000885245-26-000045:bke-8k.htm",
                "_source": {"display_names": ["BUCKLE INC (BKE) (CIK 885245)"],
                            "ciks": ["885245"], "file_date": "2026-12-03",
                            "form": "8-K",
                            "adsh": "0000885245-26-000045"}}]}})
        raise AssertionError(url)
    return fake_get


def setup_function():
    ef._ticker_cache = None


def test_resolve_cik_and_dash_dot(monkeypatch):
    monkeypatch.setattr(ef.requests, "get", fake_get_factory([]))
    assert ef.resolve_cik("bke") == ("0000885245", "BUCKLE INC")
    assert ef.resolve_cik("BRK.B")[0] == "0001067983"
    assert ef.resolve_cik("NOPE") == (None, None)


def test_filings_filter_and_primary_link(monkeypatch):
    monkeypatch.setattr(ef.requests, "get", fake_get_factory([]))
    out = ef.edgar_filings("BKE", forms="8-K")
    assert "2026-12-03" in out and "пункти 8-K: 8.01" in out
    assert ("https://www.sec.gov/Archives/edgar/data/885245/"
            "000088524526000045/bke-8k.htm") in out
    assert "10-Q" not in out.splitlines()[1]


def test_filings_unknown_ticker_no_guess(monkeypatch):
    monkeypatch.setattr(ef.requests, "get", fake_get_factory([]))
    out = ef.edgar_filings("ZZZZ")
    assert "не знайшов тікер ZZZZ" in out


def test_insider_parses_open_market_purchase(monkeypatch):
    calls = []
    monkeypatch.setattr(ef.requests, "get", fake_get_factory(calls))
    out = ef.edgar_insider("BKE")
    assert "DOE JOHN" in out
    assert "купівля на відкритому ринку" in out
    assert "1000 × 39.50 = $39,500" in out
    # raw XML fetched without the xsl rendering folder
    assert any(u.endswith("/form4.xml") and "xsl" not in u for u in calls)


def test_search_exact_phrase_and_link(monkeypatch):
    monkeypatch.setattr(ef.requests, "get", fake_get_factory([]))
    out = ef.edgar_search("special dividend", forms="8-k", days=30)
    assert "знайдено 1" in out and "BUCKLE INC" in out
    assert "неперевірені" in out


def test_fred_without_key_returns_no_numbers(monkeypatch):
    monkeypatch.delenv("FRED_API_KEY", raising=False)
    out = ef.fred_series("10y")
    assert "ключ не налаштований" in out
    assert "DGS10" not in out.split(":")[0]
    assert "ключ не налаштований" in ef.fred_snapshot()


def test_fred_series_skips_missing_dot(monkeypatch):
    monkeypatch.setenv("FRED_API_KEY", "test-key")

    def fake_get(url, headers=None, params=None, timeout=None):
        if url.endswith("/series/observations"):
            return FakeResp({"observations": [
                {"date": "2026-12-24", "value": "4.18"},
                {"date": "2026-12-23", "value": "."},
                {"date": "2026-12-22", "value": "4.10"}]})
        return FakeResp({"seriess": [{
            "title": "Market Yield on U.S. Treasury Securities at 10-Year",
            "units_short": "%", "frequency": "Daily"}]})

    monkeypatch.setattr(ef.requests, "get", fake_get)
    out = ef.fred_series("10y")
    assert "DGS10" in out and "4.18" in out
    assert "зміна = 4.18 − 4.1 = +0.08" in out
    assert "2026-12-23" not in out  # missing never read as a value


def test_fred_bad_series_code_refused(monkeypatch):
    monkeypatch.setenv("FRED_API_KEY", "test-key")
    out = ef.fred_series("../../etc/passwd")
    assert "Невірний код" in out


def test_tools_registered():
    from core.chat_tools import TOOLS
    names = {t["function"]["name"] for t in TOOLS}
    assert {"edgar_filings", "edgar_insider", "edgar_search",
            "fred_macro"} <= names
