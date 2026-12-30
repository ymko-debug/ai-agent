from datetime import datetime, timezone
from unittest.mock import patch

from core.nightly import _already_completed_today, _mark_completed, run_nightly

SECTIONS = ("_price_section", "_memory_section", "_corrections_section",
            "_netnet_section", "_special_section")


def _quiet_sections():
    # _memory_section returns (text, synthesis_ok); the rest plain text.
    return [patch(f"core.nightly.{name}",
                  return_value=("", True) if name == "_memory_section" else "")
            for name in SECTIONS]


def _marker(value):
    return [{"key": "last_completed", "value": value}]


def test_nightly_quiet():
    patches = _quiet_sections()
    for p in patches:
        p.start()
    try:
        with patch("core.nightly._already_completed_today", return_value=False), \
             patch("core.nightly._mark_completed") as mark:
            r = run_nightly()
    finally:
        for p in patches:
            p.stop()
    assert "спокійно" in r["text"]
    assert r["skipped"] is False
    mark.assert_called_once()


def test_backup_run_skipped_after_completion_today():
    with patch("core.nightly._already_completed_today", return_value=True), \
         patch("core.nightly._price_section") as price:
        r = run_nightly()
    assert r["skipped"] is True
    assert r["sent"] is False
    price.assert_not_called()


def test_one_report_per_vienna_date_despite_github_delay():
    # 18 Dec 2026: first run completed 03:19 Vienna, backup fired 06:29
    # Vienna — over 3 hours later, so the old window let both through.
    backup = datetime(2026, 12, 18, 5, 29, tzinfo=timezone.utc)  # 06:29 Vienna
    with patch("core.db.get_core_memory", return_value=_marker("2026-12-18")):
        assert _already_completed_today(backup) is True
    # Next night the marker is yesterday's date: the run goes ahead.
    next_night = datetime(2026, 12, 18, 23, 17, tzinfo=timezone.utc)  # 19 Dec 00:17 Vienna
    with patch("core.db.get_core_memory", return_value=_marker("2026-12-18")):
        assert _already_completed_today(next_night) is False


def test_no_marker_backup_runs():
    # First run failed / never sent: no marker, backup must still run.
    now = datetime(2026, 12, 18, 0, 17, tzinfo=timezone.utc)
    with patch("core.db.get_core_memory", return_value=[]):
        assert _already_completed_today(now) is False


def test_legacy_timestamp_marker_read_in_vienna_time():
    # Markers written before this change hold a UTC timestamp.
    backup = datetime(2026, 12, 18, 5, 29, tzinfo=timezone.utc)  # 06:29 Vienna
    same_day = _marker("2026-12-18T02:19:00+00:00")   # 03:19 Vienna, 18 Dec
    prev_day = _marker("2026-12-17T02:19:00+00:00")   # 03:19 Vienna, 17 Dec
    with patch("core.db.get_core_memory", return_value=same_day):
        assert _already_completed_today(backup) is True
    with patch("core.db.get_core_memory", return_value=prev_day):
        assert _already_completed_today(backup) is False


def test_vienna_midnight_boundary():
    # 23:30 UTC is already the next Vienna date in winter (UTC+1).
    late_utc = datetime(2026, 12, 18, 23, 30, tzinfo=timezone.utc)  # 19 Dec 00:30 Vienna
    with patch("core.db.get_core_memory", return_value=_marker("2026-12-19")):
        assert _already_completed_today(late_utc) is True
    with patch("core.db.get_core_memory", return_value=_marker("2026-12-18")):
        assert _already_completed_today(late_utc) is False


def test_mark_completed_writes_vienna_date():
    late_utc = datetime(2026, 12, 18, 23, 30, tzinfo=timezone.utc)  # 19 Dec Vienna
    with patch("core.db.update_core_memory") as update:
        _mark_completed(late_utc)
    update.assert_called_once_with("nightly", "last_completed", "2026-12-19",
                                   source="nightly", confidence=1.0)


def test_marker_unreadable_runs_anyway():
    with patch("core.db.get_core_memory", side_effect=RuntimeError("db down")):
        assert _already_completed_today() is False


def test_nightly_report_has_no_improvement_section():
    # Improvement proposals come only from /improve; nightly keeps
    # prices, memory review, corrections count and net-net search.
    values = {"_price_section": "PRICES", "_memory_section": ("MEMORY", True),
              "_corrections_section": "CORRECTIONS", "_netnet_section": "NETNET", "_special_section": ""}
    patches = [patch(f"core.nightly.{name}", return_value=value)
               for name, value in values.items()]
    for p in patches:
        p.start()
    try:
        with patch("core.nightly._already_completed_today", return_value=False), \
             patch("core.nightly._mark_completed"):
            r = run_nightly()
    finally:
        for p in patches:
            p.stop()
    assert r["text"] == "PRICES\n\nMEMORY\n\nCORRECTIONS\n\nNETNET"
    assert "вдосконалити" not in r["text"]


def _price_rows(below_symbols):
    rows = []
    for sym in ("LULU", "ADBE", "NVDA"):
        rows.append({"name": sym.title(), "symbol": sym, "last_price": 10,
                     "currency": "USD", "buy_price": 20,
                     "below_buy": sym in below_symbols,
                     "alerted_below": False})
    return rows


def test_prices_only_new_crossings_since_last_report():
    # alerted_below in watchlist.json resets on a fresh Render instance,
    # so the reported set must come from corememory: same names below
    # two nights running are reported once, then "none new".
    from core.nightly import _price_section
    store = {}

    def fake_get(namespace=None):
        return [{"key": k, "value": v} for k, v in store.items()]

    def fake_update(namespace, key, value, **kw):
        store[key] = value
        return True

    with patch("core.prices.check_all",
               return_value=_price_rows({"LULU", "ADBE"})), \
         patch("core.db.get_core_memory", side_effect=fake_get), \
         patch("core.db.update_core_memory", side_effect=fake_update):
        first = _price_section()
        second = _price_section()
    assert "LULU" in first and "ADBE" in first
    assert second == "🔔 Нових нижче межі купівлі нема."


def test_prices_rearm_after_climbing_back_above():
    from core.nightly import _price_section
    store = {"alerted_below": '["LULU"]'}

    def fake_get(namespace=None):
        return [{"key": k, "value": v} for k, v in store.items()]

    def fake_update(namespace, key, value, **kw):
        store[key] = value
        return True

    with patch("core.db.get_core_memory", side_effect=fake_get), \
         patch("core.db.update_core_memory", side_effect=fake_update):
        with patch("core.prices.check_all", return_value=_price_rows(set())):
            assert "нема" in _price_section()      # above again: re-armed
        with patch("core.prices.check_all",
                   return_value=_price_rows({"LULU"})):
            assert "LULU" in _price_section()      # crosses again: new


def test_memory_section_is_exactly_one_line():
    # Model restating rules over many lines must not reach Ruslana:
    # code keeps the first line only.
    from core.nightly import _memory_section
    rows = [{"namespace": "corrections", "key": "a", "value": "правило"}]
    long_answer = ("Проблема в пам'яті: дубль правила про DCF.\n"
                   "- правило один\n- правило два\n- правило три")
    with patch("core.db.get_core_memory", return_value=rows), \
         patch("core.llm.route_llm", return_value=(long_answer, "fake")):
        out, ok = _memory_section()
    assert ok is True
    assert out == "🧠 Проблема в пам'яті: дубль правила про DCF."
    assert "\n" not in out
