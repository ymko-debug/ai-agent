from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from core.nightly import _recently_completed, run_nightly

SECTIONS = ("_price_section", "_memory_section", "_corrections_section",
            "_netnet_section", "_improvement_section")


def _quiet_sections():
    return [patch(f"core.nightly.{name}", return_value="") for name in SECTIONS]


def test_nightly_quiet():
    patches = _quiet_sections()
    for p in patches:
        p.start()
    try:
        with patch("core.nightly._recently_completed", return_value=False), \
             patch("core.nightly._mark_completed") as mark:
            r = run_nightly()
    finally:
        for p in patches:
            p.stop()
    assert "спокійно" in r["text"]
    assert r["skipped"] is False
    mark.assert_called_once()


def test_backup_run_skipped_after_recent_completion():
    with patch("core.nightly._recently_completed", return_value=True), \
         patch("core.nightly._price_section") as price:
        r = run_nightly()
    assert r["skipped"] is True
    assert r["sent"] is False
    price.assert_not_called()


def test_recently_completed_window():
    now = datetime(2026, 12, 18, 0, 17, tzinfo=timezone.utc)
    fresh = [{"key": "last_completed",
              "value": (now - timedelta(hours=1)).isoformat()}]
    stale = [{"key": "last_completed",
              "value": (now - timedelta(hours=23)).isoformat()}]
    with patch("core.db.get_core_memory", return_value=fresh):
        assert _recently_completed(now) is True
    with patch("core.db.get_core_memory", return_value=stale):
        assert _recently_completed(now) is False
    with patch("core.db.get_core_memory", return_value=[]):
        assert _recently_completed(now) is False


def test_marker_unreadable_runs_anyway():
    with patch("core.db.get_core_memory", side_effect=RuntimeError("db down")):
        assert _recently_completed() is False
