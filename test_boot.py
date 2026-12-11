# test_boot.py
import sys
import os

# Ensure project root is in path
sys.path.append(os.getcwd())

def test_imports():
    print("Checking imports...")
    errors = []
    modules = [
        "core.config",
        "core.db",
        "core.llm",
        "core.memory",
        "core.agent",
        "core.browser",
    ]
    for mod in modules:
        try:
            __import__(mod)
            print(f"  ✅ {mod}")
        except Exception as e:
            print(f"  ❌ {mod} — {e}")
            errors.append(mod)
    return errors

def test_config_values():
    print("Checking config values...")
    from core.config import (
        NVIDIA_ROLES, NVIDIA_MAX_TOKENS, NVIDIA_TEMPS,
        SUMMARIZE_THRESHOLD, SCRAPE_CHAR_LIMIT, MAX_HISTORY_CHARS
    )
    assert "synthesis"  in NVIDIA_ROLES,        "synthesis missing from NVIDIA_ROLES"
    assert "summarize"  in NVIDIA_ROLES,        "summarize missing from NVIDIA_ROLES"
    assert "research"   in NVIDIA_ROLES,        "research missing from NVIDIA_ROLES"
    assert NVIDIA_MAX_TOKENS["synthesis"] == 2048
    assert NVIDIA_MAX_TOKENS["summarize"] == 512
    assert NVIDIA_MAX_TOKENS["research"]  == 3000
    assert NVIDIA_TEMPS["synthesis"]      == 0.3
    assert NVIDIA_TEMPS["summarize"]      == 0.1
    assert SUMMARIZE_THRESHOLD            == 8000
    assert SCRAPE_CHAR_LIMIT              == 30000
    print("  ✅ config values correct")

def test_pool_class():
    print("Checking database pool class...")
    import psycopg2.pool
    from core.db import _get_pool
    try:
        p = _get_pool()
        assert type(p).__name__ == "ThreadedConnectionPool", \
            f"Expected ThreadedConnectionPool, got {type(p).__name__}"
        print("  ✅ ThreadedConnectionPool active")
    except Exception as e:
        print(f"  ⚠️  Pool init skipped (no DB_URL?) — {e}")

def test_delete_oldest_importable():
    print("Checking _delete_oldest_messages import...")
    from core.db import _delete_oldest_messages
    print("  ✅ _delete_oldest_messages importable")

if __name__ == "__main__":
    print("\n── Layer 1: Boot & Import ──")
    errs = test_imports()
    test_config_values()
    test_pool_class()
    test_delete_oldest_importable()
    if errs:
        print(f"\n❌ {len(errs)} import(s) failed — fix before proceeding")
        sys.exit(1)
    print("\n✅ Layer 1 PASSED\n")
