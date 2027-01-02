"""2 Jan audit fixes: advanced candidates journaled, sheet grid
widened, UK search failure visible, clinical NCT dedupe,
per-source scan state (failure never marks the day scanned)."""
from datetime import date

import pytest

import core.advanced_events as ae
from core.advanced_events import (fetch_clinical, scan_edgar_forms,
                                  scan_uk_takeovers, weekly_advanced_scan)
from core.event_monitor import HEADER, TAB, build_row, record_candidates

MONDAY = date(2027, 1, 4)


def _study(nct, phase="PHASE3"):
    return {"protocolSection": {
        "identificationModule": {"nctId": nct, "briefTitle": "T"},
        "sponsorCollaboratorsModule": {"leadSponsor": {"name": "Sponsor"}},
        "statusModule": {"primaryCompletionDateStruct":
                         {"date": "2027-06-01", "type": "ESTIMATED"}},
        "designModule": {"phases": [phase]}}}


def test_clinical_dedupe_by_nct_across_phases():
    payloads = iter([{"studies": [_study("NCT001"), _study("NCT002")]},
                     {"studies": [_study("NCT001", "PHASE2"),
                                  _study("NCT003", "PHASE2")]}])
    out = fetch_clinical(today=MONDAY, http_get=lambda url: next(payloads))
    assert [s["nct"] for s in out] == ["NCT001", "NCT002", "NCT003"]


def test_clinical_total_failure_raises_not_empty():
    def boom(url):
        raise RuntimeError("down")
    with pytest.raises(RuntimeError):
        fetch_clinical(today=MONDAY, http_get=boom)


def test_edgar_total_failure_raises_not_empty():
    def boom(form, phrase, start, end):
        raise RuntimeError("down")
    with pytest.raises(RuntimeError):
        scan_edgar_forms(today=MONDAY, fetch=boom)


def test_uk_search_adapter_without_max_results():
    calls = []

    def search(query):  # no max_results parameter
        calls.append(query)
        return ("Possible offer for X. Rule 2.6 deadline "
                "15 January 2027.")
    out = scan_uk_takeovers(search=search, today=MONDAY)
    assert calls and len(out) == 1
    assert out[0]["event_date"] == "2027-01-15"


def test_uk_search_none_and_exception_are_failures():
    with pytest.raises(RuntimeError):
        scan_uk_takeovers(search=lambda q, max_results=6: None,
                          today=MONDAY)

    def boom(query, max_results=6):
        raise RuntimeError("search down")
    with pytest.raises(RuntimeError):
        scan_uk_takeovers(search=boom, today=MONDAY)


def _candidate():
    return {"event": "активіст / управління", "company": "Acme",
            "ticker": "ACME", "form": "SC 13D", "filed": "2027-01-04",
            "family": "activist", "source": "SEC EDGAR"}


def test_weekly_records_candidates_and_saves_complete_state(monkeypatch):
    saved, recorded = {}, []
    monkeypatch.setattr(ae, "_save", lambda state: saved.update(state))
    monkeypatch.setattr(ae, "_state", lambda: {})
    text = weekly_advanced_scan(
        MONDAY, edgar=lambda today: [_candidate()],
        clinical=lambda today: [], uk=lambda today: [],
        record=lambda cands, today: (recorded.extend(cands) or
                                     (len(cands), "")))
    assert len(recorded) == 1
    assert "підтверджено перечитуванням 1" in text
    assert saved["sources"] == {"edgar": "ok", "clinical": "ok",
                                 "uk": "ok"}
    assert saved["record"] == "ok"
    assert ae._scan_complete(saved, MONDAY)


def test_weekly_failed_source_visible_and_day_retryable(monkeypatch):
    saved = {}
    monkeypatch.setattr(ae, "_save", lambda state: saved.update(state))
    monkeypatch.setattr(ae, "_state", lambda: {})

    def boom(today):
        raise RuntimeError("uk down")
    text = weekly_advanced_scan(
        MONDAY, edgar=lambda today: [], clinical=lambda today: [],
        uk=boom, record=lambda cands, today: (0, ""))
    assert "Джерела не відповіли: uk" in text
    assert saved["sources"]["uk"] == "failed"
    assert not ae._scan_complete(saved, MONDAY)  # retry not suppressed


def test_weekly_complete_state_suppresses_legacy_too(monkeypatch):
    complete = {"date": MONDAY.isoformat(),
                "sources": {"edgar": "ok", "clinical": "ok", "uk": "ok"},
                "record": "ok"}
    monkeypatch.setattr(ae, "_state", lambda: complete)
    assert weekly_advanced_scan(MONDAY) == ""
    monkeypatch.setattr(ae, "_state",
                        lambda: {"date": MONDAY.isoformat(),
                                 "sources": {}, "record": "ok",
                                 "legacy": True})
    assert weekly_advanced_scan(MONDAY) == ""


def _sheet_http(state, column_count=23, tab_exists=True):
    def http(method, url, token, payload=None):
        state.setdefault("calls", []).append((method, url, payload))
        if "fields=sheets.properties" in url:
            if not tab_exists:
                return {"sheets": []}
            return {"sheets": [{"properties": {
                "title": TAB, "sheetId": 7,
                "gridProperties": {"columnCount": column_count}}}]}
        if method == "POST" and ":append" in url:
            state["values"] = state["values"] + payload["values"]
            return {}
        if method == "GET":
            return {"values": state["values"]}
        return {}
    return http


def test_record_expands_grid_before_header_write():
    state = {"values": [HEADER]}
    cand = {"event": "lock-up", "company": "Acme", "ticker": "ACME",
            "filed": "2027-01-04", "event_date": "2027-07-03",
            "source": "SEC"}
    n, err = record_candidates(
        [cand], today=MONDAY, sheet_api=lambda: ("sid", "tok", ""),
        http=_sheet_http(state, column_count=23))
    assert (n, err) == (1, "")
    appends = [payload for method, url, payload in state["calls"]
               if payload and "appendDimension" in str(payload)]
    assert appends == [{"requests": [{"appendDimension": {
        "sheetId": 7, "dimension": "COLUMNS",
        "length": len(HEADER) - 23}}]}]


def test_record_new_tab_created_at_full_width():
    state = {"values": [HEADER]}
    n, err = record_candidates(
        [], today=MONDAY, sheet_api=lambda: ("sid", "tok", ""),
        http=_sheet_http(state, tab_exists=False))
    assert (n, err) == (0, "")
    adds = [payload for method, url, payload in state["calls"]
            if payload and "addSheet" in str(payload)]
    assert adds[0]["requests"][0]["addSheet"]["properties"][
        "gridProperties"]["columnCount"] == len(HEADER)


def test_tickerless_clinical_candidates_do_not_collide():
    state = {"values": [HEADER]}
    base = {"event": "клінічний результат (фаза 2/3)", "company": "Sponsor",
            "ticker": "", "family": "clinical",
            "event_date": "2027-06-01"}
    cands = [{**base, "nct": "NCT001",
              "source": "https://clinicaltrials.gov/study/NCT001"},
             {**base, "nct": "NCT002",
              "source": "https://clinicaltrials.gov/study/NCT002"}]
    n, err = record_candidates(
        cands, today=MONDAY, sheet_api=lambda: ("sid", "tok", ""),
        http=_sheet_http(state, column_count=len(HEADER)))
    assert (n, err) == (2, "")
    # Same candidates again: deduped, nothing new.
    n, err = record_candidates(
        cands, today=MONDAY, sheet_api=lambda: ("sid", "tok", ""),
        http=_sheet_http(state, column_count=len(HEADER)))
    assert (n, err) == (0, "")
    assert len(build_row(cands[0], MONDAY)) == len(HEADER)
