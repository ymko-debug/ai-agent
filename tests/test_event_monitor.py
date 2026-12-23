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
