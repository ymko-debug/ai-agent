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

def test_deal_price_explicit_cash_only():
    from core.event_monitor import parse_deal_price
    assert parse_deal_price("receive $3.05 per share in cash") == 3.05
    assert parse_deal_price("$32.34 in cash per share") == 32.34
    assert parse_deal_price("cash consideration of $10.50 per share") == 10.50
    # generic $ amounts are not deal prices (SWKS -58.6% lesson)
    assert parse_deal_price("cash consideration of $5 billion") is None
    assert parse_deal_price("merger consideration valued at $90") is None
    assert parse_deal_price("0.5 shares of acquirer stock per share") is None

def test_spread_gate_rejects_reading_errors():
    # SWKS-like: deal far below market -> -58.6% must not publish
    m = spread_metrics(41.4, 100.0)
    assert m["spread_pct"] is None and m["spread_error"] < -20
    assert "помилка читання" in m["formula"]
    m2 = spread_metrics(200.0, 100.0)
    assert m2["spread_pct"] is None and m2["spread_error"] > 50
    assert spread_metrics(96.5, 100.0)["spread_pct"] == -3.5

def test_record_verified_by_reread():
    from core.event_monitor import record_candidates, TAB, HEADER
    cand = {"event": "lock-up", "company": "Acme", "ticker": "ACME",
            "filed": "2026-12-22", "event_date": "2027-06-20",
            "source": "SEC", "formula": "f"}
    state = {"values": [HEADER], "appended": False}
    def http(method, url, token, payload=None):
        if "fields=sheets" in url:
            return {"sheets": [{"properties": {"title": TAB}}]}
        if method == "POST" and ":append" in url:
            state["appended"] = True
            return {}
        if method == "GET":
            return {"values": state["values"]}
        return {}
    # append accepted but row absent on reread -> not counted, named
    n, err = record_candidates([cand], today=date(2026, 12, 23),
                               sheet_api=lambda: ("sid", "tok", ""), http=http)
    assert state["appended"] and n == 0 and "ACME" in err
    # row present on reread -> verified
    from core.event_monitor import build_row
    state["values"] = [HEADER, build_row(cand, date(2026, 12, 23))]
    cand2 = {**cand, "ticker": "BETA", "company": "Beta"}
    def http2(method, url, token, payload=None):
        if "fields=sheets" in url:
            return {"sheets": [{"properties": {"title": TAB}}]}
        if method == "POST" and ":append" in url:
            state["values"] = state["values"] + payload["values"]
            return {}
        if method == "GET":
            return {"values": state["values"]}
        return {}
    n, err = record_candidates([cand2], today=date(2026, 12, 23),
                               sheet_api=lambda: ("sid", "tok", ""), http=http2)
    assert n == 1 and err == ""
    # dedupe by event_date: same candidate again -> nothing new
    n, err = record_candidates([cand2], today=date(2026, 12, 23),
                               sheet_api=lambda: ("sid", "tok", ""), http=http2)
    assert n == 0 and err == ""

def test_decision_tool_fields():
    from core.event_monitor import (parse_conditions, parse_financing,
                                    decision_metrics, parse_closing, enrich)
    txt=("$100.00 per share in cash. Outside date March 23, 2027. "
         "Subject to Hart-Scott-Rodino antitrust approval and stockholder approval. "
         "Not subject to a financing condition. Reverse termination fee $50 million.")
    assert parse_closing(txt)=="2027-03-23"
    assert "HSR" in parse_conditions(txt) and "голосування" in parse_conditions(txt)
    assert "не є умовою" in parse_financing(txt)
    dm=decision_metrics(100,96.5,75,"2027-03-23",date(2026,12,23),100000)
    assert dm["downside_pct"]==-22.28 and dm["liquidity_usd_day"]==9650000
    assert dm["annualized_ev_pct"] is not None and "очікувана вартість =" in dm["formula"]
    c={"event":"поглинання","company":"Beta","ticker":"BETA","cik":"2",
       "filed":"2026-12-18","form":"DEFM14A"}
    e=enrich(c,price_fn=lambda t:(96.5,"USD"),volume_fn=lambda t:100000,
             text_fn=lambda c:txt,today=date(2026,12,23),
             history_fn=lambda t,d:75)
    assert e["closing"]=="2027-03-23" and e["unaffected_price"]==75
    assert e["expected_value_pct"]!="нема даних" and "HSR" in e["conditions"]
    assert decision_metrics(100,96.5,None)["expected_value_pct"]=="нема даних"
