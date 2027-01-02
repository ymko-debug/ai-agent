from datetime import date

from core.advanced_events import (
    JOURNAL_FIELDS, calibration_error, expected_value, implied_probability,
    journal_row, parse_clinical_studies, parse_pdufa, parse_possible_offer,
    review_dates, rule26_deadline, scan_edgar_forms, weekly_advanced_scan)
from core.event_monitor import HEADER, build_row
from core.index_events import attach_flow_ratio, flow_ratio, parse_extracted


def test_journal_fields_appended_to_monitor_header():
    assert len(HEADER) == 40
    assert HEADER[-len(JOURNAL_FIELDS):] == JOURNAL_FIELDS
    row = build_row({"event": "поглинання", "company": "X", "ticker": "X",
                     "filed": "2027-01-04", "price": 10.0,
                     "closing": "2027-03-31"}, date(2027, 1, 4))
    assert len(row) == len(HEADER)
    journal = row[-len(JOURNAL_FIELDS):]
    assert journal[1] == 10.0                      # discovery price fixed
    assert "підписана угода" in journal[3]         # family
    assert journal[11] == "no"                     # discovery != admission
    assert "HSR" in journal[10]                    # falsification written
    assert journal[13].startswith("2027-03-01")    # T-30 before closing


def test_review_dates_and_unknown():
    assert review_dates("2027-06-28") == (
        "2027-05-29 / 2027-06-21 / 2027-06-27 / 2027-06-28 / 2027-07-28")
    assert review_dates("") == "нема даних"
    assert review_dates("Q1 2027") == "нема даних"


def test_expected_value_formula_and_bad_probabilities():
    out = expected_value([("успіх", 0.8, 10.0), ("зрив", 0.2, -40.0)],
                         costs_pct=1.0)
    assert out["ev_pct"] == -1.0
    assert "0.800×10.00%" in out["formula"]
    bad = expected_value([("успіх", 0.8, 10.0)])
    assert bad["ev_pct"] == "нема даних"  # never silently normalised


def test_implied_probability_labelled_market_pricing():
    out = implied_probability(2.75, 3.05, 1.39)  # SPWH example
    assert out["p_pct"] == 81.9
    assert "не наш прогноз" in out["formula"]
    assert implied_probability(2.75, None, 1.39)["p_pct"] == "нема даних"


def test_calibration_error():
    assert calibration_error(0.8, 1) == 0.04
    assert calibration_error(0.8, 0) == 0.64
    assert calibration_error(1.5, 1) == "нема даних"


def test_journal_row_unknowns_explicit():
    row = journal_row({"family": "clinical"}, date(2027, 1, 4))
    assert len(row) == len(JOURNAL_FIELDS)
    assert row[1] == "нема даних" and row[11] == "no"
    assert "первинну кінцеву точку" in row[10]


def _efts_hit(form="SC 13D"):
    return {"hits": {"hits": [{
        "_id": "0001-27-000001:doc.htm",
        "_source": {"display_names": ["Acme Corp (ACME) (CIK 000123)"],
                    "ciks": ["000123"], "file_date": "2027-01-04",
                    "form": form, "adsh": "0001-27-000001"}}]}}


def test_scan_edgar_forms_family_and_source():
    seen = []

    def fetch(form, phrase, start, end):
        seen.append(form)
        return _efts_hit(form) if form == "SC 13D" else {"hits": {"hits": []}}

    out = scan_edgar_forms(today=date(2027, 1, 4), fetch=fetch)
    assert "SC TO-T" in seen and "424B5" in seen
    assert len(out) == 1
    assert out[0]["family"] == "activist"
    assert out[0]["source_level"].startswith("1")


def test_parse_clinical_studies_horizon_and_no_ticker_guess():
    payload = {"studies": [
        {"protocolSection": {
            "identificationModule": {"nctId": "NCT001", "briefTitle": "T"},
            "sponsorCollaboratorsModule": {"leadSponsor": {"name": "ModernaTX, Inc."}},
            "statusModule": {"primaryCompletionDateStruct":
                             {"date": "2027-06", "type": "ESTIMATED"}},
            "designModule": {"phases": ["PHASE3"]}}},
        {"protocolSection": {
            "identificationModule": {"nctId": "NCT002", "briefTitle": "Old"},
            "sponsorCollaboratorsModule": {"leadSponsor": {"name": "Old Co"}},
            "statusModule": {"primaryCompletionDateStruct":
                             {"date": "2028-06-01", "type": "ESTIMATED"}},
            "designModule": {"phases": ["PHASE2"]}}}]}
    out = parse_clinical_studies(payload, today=date(2027, 1, 4))
    assert len(out) == 1
    assert out[0]["ticker"] == ""  # sponsor mapping never guessed
    assert out[0]["event_date"] == "2027-06-01"
    assert "вікно" in out[0]["date_certainty"]


def test_parse_pdufa_explicit_only():
    text = ("The FDA granted priority review with a PDUFA target action "
            "date of June 28, 2027.")
    assert parse_pdufa(text) == "2027-06-28"
    assert parse_pdufa("decision expected in Q2 2027") is None


def test_uk_rule26_deadline_and_parse():
    assert rule26_deadline("2027-01-15") == "2027-02-12"
    assert rule26_deadline("bad") is None
    parsed = parse_possible_offer(
        "Possible offer for Imperial Brands. Under Rule 2.6 the bidder "
        "must announce by 5.00 p.m. on 15 January 2027.")
    assert parsed["event_date"] == "2027-01-15"
    assert parse_possible_offer("rumour of a bid") is None
    ext = parse_possible_offer(
        "Possible offer; extension of the Rule 2.6 deadline to "
        "12 February 2027 was granted.",
        announcement_date="2027-01-15")
    assert ext["event_date"] == "2027-02-12"


def test_flow_ratio_formula_and_hypothesis_label():
    out = flow_ratio(12_700_000_000, 5_000_000_000)
    assert out["flow_ratio"] == 2.54 and out["passes_hypothesis"] is True
    assert "гіпотеза" in out["formula"]
    assert flow_ratio(None, 5_000_000_000)["flow_ratio"] == "нема даних"
    assert flow_ratio(100, 0)["flow_ratio"] == "нема даних"


def test_attach_flow_ratio_with_turnover_fn():
    event = {"ticker": "ANT", "forced_flow_usd": 12_700_000_000}
    attach_flow_ratio(event, turnover_fn=lambda t: 5_000_000_000)
    assert event["flow_ratio"] == 2.54
    event2 = {"ticker": "X", "forced_flow_usd": None}
    attach_flow_ratio(event2, turnover_fn=lambda t: 1_000_000)
    assert event2["flow_ratio"] == "нема даних"


def test_parse_extracted_forced_flow_numeric_only_from_source():
    sample = """[
    {"index":"Nasdaq-100","company":"Big","ticker":"BIG","action":"addition",
     "kind":"direct","announcement_date":"2027-01-04",
     "effective_date":"2027-01-11","forced_buying":"$12.7bn",
     "forced_flow_usd":12700000000,"source":"x"},
    {"index":"S&P 500","company":"Small","ticker":"SML","action":"addition",
     "kind":"direct","announcement_date":"2027-01-04",
     "effective_date":"2027-01-11","forced_flow_usd":"lots","source":"x"}]"""
    rows = parse_extracted(sample)
    assert rows[0]["forced_flow_usd"] == 12_700_000_000.0
    assert rows[1]["forced_flow_usd"] is None


def test_weekly_advanced_scan_monday_only_and_sections(monkeypatch):
    import core.advanced_events as ae
    monkeypatch.setattr(ae, "_save", lambda state: None)
    monkeypatch.setattr(ae, "_state", lambda: {})
    assert weekly_advanced_scan(date(2027, 1, 5)) == ""  # Tuesday
    text = weekly_advanced_scan(
        date(2027, 1, 4), force=True,  # Monday
        edgar=lambda today: [{"event": "активіст / управління",
                              "company": "Acme", "ticker": "ACME",
                              "form": "SC 13D", "filed": "2027-01-04",
                              "family": "activist", "source": "SEC EDGAR"}],
        clinical=lambda today: [],
        uk=lambda today: [{"event_date": "2027-02-12",
                           "date_certainty": "точна", "source": "RNS lead"}],
        record=lambda candidates, today: (len(candidates), ""))
    assert "SC 13D" in text and "Rule 2.6" in text
    assert "Вердикту купувати нема" in text
