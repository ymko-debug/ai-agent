from datetime import date
from core.event_monitor import (overhang_metrics, spread_metrics, holder_type,
                                flow_gate, scan_candidates, build_row, weekly_scan)

def test_overhang():
    m = overhang_metrics(303_000_000, 1_000_000_000, 150_000_000)
    assert abs(m["pct_of_float"] - 30.3) < 0.01
    assert abs(m["days_of_volume"] - 2.02) < 0.01
    assert overhang_metrics(100)["days_of_volume"] == "нема даних"

def test_spread_implied():
    m = spread_metrics(100, 96.5, 75, "2027-03-23", today=date(2026, 12, 23))
    assert m["spread_pct"] == 3.63
    assert m["implied_probability_pct"] == 86.0
    assert m["annualized_pct"] is not None
    assert spread_metrics(100, 96.5)["implied_probability_pct"] == "нема даних"

def test_holder_and_gate():
    assert holder_type("venture capital backed") == "VC"
    assert holder_type("sponsor shares") == "PE/спонсор"
    assert holder_type("index fund buying") == "пасивні фонди"
    assert holder_type("") == "нема даних"
    assert flow_gate(2.0) and not flow_gate(0.5) and flow_gate("нема даних")

def _payload(name, cik):
    return {"hits": {"hits": [{"_source": {
        "display_names": [name], "ciks": [cik],
        "file_date": "2026-12-22", "form": "8-K"}}]}}

def test_scan_narrow_dedupe():
    def fetch(form, phrase, start, end):
        if form == "424B4":
            return _payload("Acme Corp (ACME) (CIK 0001)", "0001")
        if form == "8-K":
            return _payload("Beta Inc (BETA) (CIK 0002)", "0002")
        return {"hits": {"hits": []}}
    out = scan_candidates(today=date(2026, 12, 23), fetch=fetch)
    assert [c["ticker"] for c in out] == ["ACME", "BETA"]
    assert out[0]["event"] == "lock-up"

def test_weekly_scan_records_large_only(monkeypatch):
    cands = [{"event": "lock-up", "company": "Acme", "ticker": "ACME",
              "cik": "1", "filed": "2026-12-22", "form": "424B4",
              "source": "SEC"}]
    import core.event_monitor as em
    monkeypatch.setattr(em, "enrich", lambda c: {**c, "shares": 10,
                        "days_of_volume": 5.0, "formula": "f"})
    text = weekly_scan(today=date(2026, 12, 21), scan=lambda today: cands,
                       record=lambda cs, today: (len(cs), ""))
    assert "ACME" in text and "записано" in text
    monkeypatch.setattr(em, "enrich", lambda c: {**c, "shares": 10,
                        "days_of_volume": 0.2, "formula": "f"})
    assert weekly_scan(today=date(2026, 12, 21), scan=lambda today: cands,
                       record=lambda cs, today: (len(cs), "")) == ""

def test_build_row_unknowns_explicit():
    row = build_row({"event": "спін-оф", "company": "X", "ticker": "X",
                     "filed": "2026-12-22", "source": "SEC"},
                    today=date(2026, 12, 23))
    assert row[7] == "нема даних" and "неперевірений" in row[14]

def test_lockup_expiry_and_locked_shares():
    from core.event_monitor import (lockup_expiry, parse_locked_shares,
                                    parse_deal_price, enrich)
    assert lockup_expiry("2026-12-17") == "2027-06-15"
    assert parse_locked_shares(
        "12,345,678 shares will be subject to lock-up agreements") == 12345678
    assert parse_deal_price("receive $3.05 per share in cash") == 3.05
    c = {"event": "lock-up", "company": "Acme", "ticker": "ACME",
         "cik": "1", "filed": "2026-12-17", "form": "424B4"}
    e = enrich(c, price_fn=lambda t: (10, "USD"),
               volume_fn=lambda t: 1_000_000,
               text_fn=lambda c: "5,000,000 shares subject to lock-up")
    assert e["event_date"] == "2027-06-15"
    assert e["days_of_volume"] == 5.0
    assert "180" in e["formula"] and "5,000,000" in e["formula"]

def test_merger_spread_not_outstanding():
    from core.event_monitor import enrich
    c = {"event": "поглинання", "company": "Beta", "ticker": "BETA",
         "cik": "2", "filed": "2026-12-18", "form": "8-K"}
    e = enrich(c, price_fn=lambda t: (96.5, "USD"),
               volume_fn=lambda t: 1000,
               text_fn=lambda c: ("$100.00 per share in cash. "
                                  "Outside date March 23, 2027."),
               today=date(2026, 12, 23))
    assert e["deal_price"] == 100.0 and e["spread_pct"] == 3.63
    assert e["annualized_pct"] is not None
    assert e["days_of_volume"] == "нема даних"
    assert "Спред =" in e["formula"]
