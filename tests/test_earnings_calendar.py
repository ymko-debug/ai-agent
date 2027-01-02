"""Earnings calendar: official only from primary sources, estimates
labelled, absence explicit, 7-day cache, batch cap.  No network."""
from datetime import date

from core.earnings_calendar import earnings_calendar

TODAY = date(2027, 1, 2)


def _search_factory(pages):
    def search(query):
        return "\n".join(pages)
    return search


def test_official_date_from_company_ir_with_source_url():
    url = "https://investor.example.com/ir/earnings"
    out = earnings_calendar(
        ["EXMP"], "Example Corp", today=TODAY, use_cache=False,
        search=_search_factory([url]),
        fetch=lambda u: "Investor Relations: Q4 earnings results will be "
                        "released on February 5, 2027 after market close.")
    assert "офіційна дата звіту 2027-02-05" in out
    assert url in out


def test_japanese_date_from_exchange_page():
    url = "https://www.jpx.co.jp/listing/event-schedules/financial-announcement/"
    out = earnings_calendar(
        ["2193.T"], "Cookpad", today=TODAY, use_cache=False,
        search=_search_factory([url]),
        fetch=lambda u: "2193 決算発表予定日 2027年2月5日")
    assert "офіційна дата звіту 2027-02-05" in out
    assert url in out


def test_aggregator_date_is_estimate_never_official():
    url = "https://www.zacks.com/stock/quote/EXMP/earnings-calendar"
    out = earnings_calendar(
        ["EXMP"], today=TODAY, use_cache=False,
        search=_search_factory([url]),
        fetch=lambda u: "Earnings date February 11, 2027, quarterly results")
    assert "офіційної нема" in out
    assert "ОЦІНКА" in out and "НЕ офіційна дата" in out
    assert "2027-02-11" in out and url in out
    assert "офіційна дата звіту" not in out


def test_no_date_anywhere_says_official_none():
    out = earnings_calendar(
        ["EXMP"], today=TODAY, use_cache=False,
        search=lambda q: "no links here",
        fetch=lambda u: "")
    assert "офіційної нема" in out
    assert "ОЦІНКА" not in out


def test_past_date_is_not_next_earnings():
    url = "https://example.com/investor-relations/results"
    out = earnings_calendar(
        ["EXMP"], today=TODAY, use_cache=False,
        search=_search_factory([url]),
        fetch=lambda u: "Earnings results were released on November 5, 2026.")
    assert "офіційної нема" in out


def test_cache_second_call_does_not_search(tmp_path, monkeypatch):
    import core.earnings_calendar as ec
    monkeypatch.setattr(ec, "_CACHE_PATH", str(tmp_path / "cache.json"))
    url = "https://example.com/ir/results"
    calls = {"n": 0}

    def search(q):
        calls["n"] += 1
        return url

    fetch = lambda u: "earnings results February 5, 2027 investor relations"
    first = earnings_calendar(["EXMP"], today=TODAY, search=search, fetch=fetch)
    second = earnings_calendar(["EXMP"], today=TODAY, search=search, fetch=fetch)
    assert "2027-02-05" in first and "2027-02-05" in second
    assert "кеш" in second
    assert calls["n"] == 1


def test_batch_cap_and_empty_input():
    out = earnings_calendar([f"T{i}" for i in range(20)], today=TODAY,
                            use_cache=False, search=lambda q: "",
                            fetch=lambda u: "")
    assert "максимум 15" in out
    assert "Помилка" in earnings_calendar([], today=TODAY)
