"""Run log: visible journal of runs, command «журнал запусків»."""
import sys
import types

import pytest


@pytest.fixture()
def fake_db(monkeypatch):
    store = {}
    db = types.ModuleType("core.db")

    def update_core_memory(namespace, key, value, source=None, confidence=1.0):
        store.setdefault(namespace, {})[key] = value

    def get_core_memory(namespace=None):
        rows = []
        for ns, items in store.items():
            if namespace and ns != namespace:
                continue
            for key in sorted(items):
                rows.append({"namespace": ns, "key": key, "value": items[key]})
        return rows

    def delete_core_memory(namespace, key):
        return store.get(namespace, {}).pop(key, None) is not None

    db.update_core_memory = update_core_memory
    db.get_core_memory = get_core_memory
    db.delete_core_memory = delete_core_memory
    monkeypatch.setitem(sys.modules, "core.db", db)
    sys.modules.pop("core.run_log", None)
    import importlib
    mod = importlib.import_module("core.run_log")
    return mod, store


def _entry(i=1):
    return {"channel": "telegram", "input": f"питання {i}",
            "model": "GLM", "fallback": False,
            "tools": [{"name": "check_prices", "args": {}, "result": "ok"}],
            "errors": [], "result": "відповідь", "duration_s": 1.2}


def test_record_and_list_runs(fake_db):
    mod, store = fake_db
    mod.record_run(_entry(1))
    mod.record_run(_entry(2))
    out = mod.handle_run_log_command("журнал запусків")
    assert "питання 1" in out["answer"]
    assert "питання 2" in out["answer"]


def test_run_detail_by_number(fake_db):
    mod, _ = fake_db
    mod.record_run(_entry(1))
    out = mod.handle_run_log_command("журнал запусків 1")
    assert "check_prices" in out["answer"]
    assert "telegram" in out["answer"]


def test_not_a_command_returns_none(fake_db):
    mod, _ = fake_db
    assert mod.handle_run_log_command("привіт") is None


def test_secrets_never_logged(fake_db):
    mod, store = fake_db
    e = _entry()
    e["tools"] = [{"name": "web_search",
                   "args": {"query": "x", "api_key": "SECRET123"},
                   "result": "ok"}]
    mod.record_run(e)
    assert "SECRET123" not in str(store)


def test_prunes_to_keep(fake_db, monkeypatch):
    mod, store = fake_db
    monkeypatch.setattr(mod, "KEEP", 3)
    for i in range(6):
        mod.record_run(_entry(i))
    assert len(store["run_log"]) == 3


def test_log_failure_never_raises(fake_db, monkeypatch):
    mod, _ = fake_db
    db = sys.modules["core.db"]
    monkeypatch.setattr(db, "update_core_memory",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError()))
    mod.record_run(_entry())  # must not raise


def test_checkpoint_is_persisted_and_shown(fake_db):
    mod, store = fake_db
    e = _entry()
    e.update({
        "route": "analytical", "max_rounds": 30,
        "checkpoint": {
            "reason": "ліміт кроків", "route": "analytical",
            "max_rounds": 30, "task": "заповни пропуски",
            "tools_grouped": {"company_financials": 22, "edit_sheet": 3},
            "confirmed_writes": [{
                "name": "edit_sheet",
                "result": "Записано і перевірено перечитуванням"}],
            "unconfirmed_writes": [],
            "continuation": "Продовжуй з чекпоінта",
        },
    })
    mod.record_run(e)
    assert "company_financials" in str(store)
    assert "Продовжуй з чекпоінта" in str(store)
    out = mod.handle_run_log_command("журнал запусків 1")
    assert "Чекпоінт: ліміт кроків" in out["answer"]
    assert "company_financials×22" in out["answer"]
    assert "Підтверджений запис edit_sheet" in out["answer"]
