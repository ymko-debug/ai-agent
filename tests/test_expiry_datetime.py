"""expires_at from Postgres is datetime, not str — prompt must not crash."""
import sys
import types
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

from core.memory import (
    expiry_date_str, format_core_memory_for_prompt, format_memory_by_namespace,
)

FUTURE = datetime.now() + timedelta(days=30)
PAST = datetime.now() - timedelta(days=1)


def fact(expires):
    return {"namespace": "user", "key": "k", "value": "v",
            "confidence": 0.9, "source": "t", "expires_at": expires}


@contextmanager
def fake_db(facts):
    db = types.ModuleType("core.db")
    db.get_core_memory = lambda namespace=None: facts
    db.search_memory_semantic = lambda **kw: facts
    with patch.dict(sys.modules, {"core.db": db}):
        yield


def test_expiry_date_str_all_types():
    assert expiry_date_str(datetime(2027, 2, 3, 4, 5)) == "2027-02-03"
    assert expiry_date_str(date(2027, 2, 3)) == "2027-02-03"
    assert expiry_date_str("2027-02-03T04:05:00") == "2027-02-03"
    assert expiry_date_str("2027-02-03T04:05:00Z") == "2027-02-03"
    assert expiry_date_str(None) == ""
    assert expiry_date_str("") == ""


def test_prompt_format_datetime_string_none():
    facts = [fact(FUTURE), fact("2999-01-01T00:00:00"), fact(None)]
    with fake_db(facts):
        out = format_core_memory_for_prompt("")
    assert f"[expires {FUTURE.date().isoformat()}]" in out
    assert "[expires 2999-01-01]" in out
    assert out.count("[expires") == 2


def test_namespace_filter_datetime_expired():
    facts = [fact(FUTURE), fact(PAST), fact(None),
             fact("2000-01-01T00:00:00")]
    with fake_db(facts):
        out = format_memory_by_namespace(["user"])
    assert out.count("k = v") == 2  # future + no-expiry only


def test_namespace_filter_date_only_string_valid_today():
    today = date.today().isoformat()
    facts = [fact(today)]
    with fake_db(facts):
        out = format_memory_by_namespace(["user"])
    assert out.count("k = v") == 1


def test_empty_string_expiry_is_not_expired():
    facts = [fact("")]
    with fake_db(facts):
        out = format_memory_by_namespace(["user"])
    assert out.count("k = v") == 1


def test_namespace_filter_z_suffix_and_aware_datetime():
    facts = [fact("2999-01-01T00:00:00Z"),
             fact("2000-01-01T00:00:00Z"),
             fact(datetime.now(timezone.utc) + timedelta(days=30)),
             fact(datetime.now(timezone.utc) - timedelta(days=1))]
    with fake_db(facts):
        out = format_memory_by_namespace(["user"])
    assert out.count("k = v") == 2  # future Z + future aware only
