"""Retention cleanup: llm_traces 30d, call_log 90d,
telegram_updates 30d, stale pending active_tasks 30d.

Mocks DbConn — no real database is touched.
"""
import core.db as db


class FakeCursor:
    def __init__(self, recorder, fail_tables=()):
        self.recorder = recorder
        self.fail_tables = fail_tables
        self.rowcount = 0

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        for table in self.fail_tables:
            if f"DELETE FROM {table}" in sql:
                raise RuntimeError(f"relation {table} does not exist")
        self.recorder.append((sql, params))
        self.rowcount = 7


class FakeConn:
    def __init__(self, recorder, fail_tables=()):
        self.recorder = recorder
        self.fail_tables = fail_tables

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def cursor(self):
        return FakeCursor(self.recorder, self.fail_tables)


def _install(monkeypatch, fail_tables=()):
    recorder = []
    monkeypatch.setattr(
        db, "DbConn", lambda: FakeConn(recorder, fail_tables))
    return recorder


def test_default_windows_and_batch(monkeypatch):
    recorder = _install(monkeypatch)
    deleted = db.purge_retention()
    assert deleted == {"llm_traces": 7, "call_log": 7,
                       "telegram_updates": 7, "active_tasks": 7}
    by_table = {}
    for sql, params in recorder:
        for table in db.RETENTION_DAYS:
            if f"DELETE FROM {table}" in sql:
                by_table[table] = (sql, params)
    assert set(by_table) == set(db.RETENTION_DAYS)
    # windows: traces 30, call_log 90, telegram 30, active_tasks 30
    assert by_table["llm_traces"][1] == (30, db.RETENTION_BATCH)
    assert by_table["call_log"][1] == (90, 90, db.RETENTION_BATCH)
    assert by_table["telegram_updates"][1] == (30, db.RETENTION_BATCH)
    assert by_table["active_tasks"][1] == (30, db.RETENTION_BATCH)
    # every delete is batch-bounded
    for sql, _ in by_table.values():
        assert "LIMIT %s" in sql


def test_active_tasks_only_stale_pending(monkeypatch):
    recorder = _install(monkeypatch)
    db.purge_retention()
    sql = next(s for s, _ in recorder if "DELETE FROM active_tasks" in s)
    assert "task_status = 'pending'" in sql
    assert "updated_at <" in sql


def test_call_log_requires_both_timestamp_and_date_old(monkeypatch):
    recorder = _install(monkeypatch)
    db.purge_retention()
    sql = next(s for s, _ in recorder if "DELETE FROM call_log" in s)
    assert "timestamp <" in sql
    assert "date <" in sql


def test_one_table_failure_does_not_block_others(monkeypatch):
    recorder = _install(monkeypatch, fail_tables=("telegram_updates",))
    deleted = db.purge_retention()
    assert deleted["telegram_updates"] == 0
    assert deleted["llm_traces"] == 7
    assert deleted["call_log"] == 7
    assert deleted["active_tasks"] == 7


def test_bad_window_skipped_not_deleted(monkeypatch):
    recorder = _install(monkeypatch)
    deleted = db.purge_retention(days={"llm_traces": 0,
                                       "call_log": -5})
    assert deleted["llm_traces"] == 0
    assert deleted["call_log"] == 0
    assert not any("DELETE FROM llm_traces" in s for s, _ in recorder)
    assert not any("DELETE FROM call_log" in s for s, _ in recorder)
    assert deleted["telegram_updates"] == 7
