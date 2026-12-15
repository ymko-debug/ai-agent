"""Tool log tests with an in-memory fake core.db (no database needed)."""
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
    core = types.ModuleType("core")
    core.__path__ = []
    monkeypatch.setitem(sys.modules, "core", core)
    monkeypatch.setitem(sys.modules, "core.db", db)
    sys.modules.pop("core.tool_log", None)
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "core.tool_log",
        __file__.rsplit("/tests/", 1)[0] + "/core/tool_log.py")
    mod = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "core.tool_log", mod)
    spec.loader.exec_module(mod)
    return mod, store


def test_logs_query_and_result(fake_db):
    mod, store = fake_db
    mod.log_tool("web_search", {"query": "Cookpad 2193.T balance sheet"},
                 "Тижневик Української Православної Церкви…")
    (value,) = store["tool_log"].values()
    assert "web_search" in value
    assert "Cookpad 2193.T" in value
    assert "Православної" in value


def test_unsafe_args_are_dropped(fake_db):
    mod, store = fake_db
    mod.log_tool("web_search", {"query": "x", "api_key": "SECRET123"}, "ok")
    (value,) = store["tool_log"].values()
    assert "SECRET123" not in value


def test_command_lists_last_calls(fake_db):
    mod, _ = fake_db
    assert mod.handle_tool_log_command("привіт") is None
    empty = mod.handle_tool_log_command("журнал інструментів")
    assert "порожній" in empty["answer"]
    mod.log_tool("company_financials", {"symbol": "2193.T"}, "NCAV …")
    out = mod.handle_tool_log_command("Журнал інструментів")
    assert "company_financials" in out["answer"]
    assert "2193.T" in out["answer"]


def test_prunes_to_keep(fake_db, monkeypatch):
    mod, store = fake_db
    monkeypatch.setattr(mod, "KEEP", 3)
    for i in range(6):
        mod.log_tool("check_prices", {}, f"result {i}")
    assert len(store["tool_log"]) == 3


def test_log_failure_never_raises(fake_db, monkeypatch):
    mod, _ = fake_db
    db = sys.modules["core.db"]
    def boom(*a, **k):
        raise RuntimeError("db down")
    monkeypatch.setattr(db, "update_core_memory", boom)
    mod.log_tool("web_search", {"query": "x"}, "y")  # must not raise
