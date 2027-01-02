"""Tests for create_sheet_tab (2 Jan 2027 «Розклад звітів» case).

The tab did not exist, edit_sheet got Sheets API 400, and no tool
could create it. create_sheet_tab is bounded like edit_sheet:
allowlisted file NAME only, plain title, idempotent, verified by
re-reading the tab list. All HTTP/credentials mocked.
"""
import sys
import types
from unittest.mock import patch

import core.sheet_results as sr
from core.sheet_results import create_sheet_tab
from core.sheet_thresholds import DEFAULT_SHEET_ID


class _Resp:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self.text = ""
        self._payload = payload or {}

    def json(self):
        return self._payload


class _FakeClient:
    calls = []
    tabs = []
    fail_post = False
    hide_created = False

    def __init__(self, *a, **kw):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get(self, url, headers=None):
        type(self).calls.append(("GET", url, None))
        sheets = [{"properties": {"title": t, "index": i, "sheetId": i}}
                  for i, t in enumerate(type(self).tabs)]
        return _Resp(200, {"sheets": sheets})

    def post(self, url, headers=None, json=None):
        type(self).calls.append(("POST", url, json))
        if type(self).fail_post:
            return _Resp(400)
        title = json["requests"][0]["addSheet"]["properties"]["title"]
        if not type(self).hide_created:
            type(self).tabs.append(title)
        return _Resp(200)


def _fake_google_modules():
    mods = {}
    for name in ("google", "google.auth", "google.auth.transport",
                 "google.auth.transport.requests", "google.oauth2",
                 "google.oauth2.service_account"):
        mods[name] = types.ModuleType(name)

    class _Creds:
        token = "test-token"

        @classmethod
        def from_service_account_info(cls, info, scopes=None):
            return cls()

        def refresh(self, request):
            pass

    mods["google.auth.transport.requests"].Request = object
    mods["google.oauth2.service_account"].Credentials = _Creds
    return mods


def _run(fn, monkeypatch, tabs=("Панель", "Аркуш1")):
    _FakeClient.calls = []
    _FakeClient.tabs = list(tabs)
    _FakeClient.fail_post = False
    _FakeClient.hide_created = False
    monkeypatch.delenv("BUFFETT_SHEET_ID", raising=False)
    with patch.dict(sys.modules, _fake_google_modules()), \
         patch("core.sheet_thresholds._credentials_info",
               return_value={"type": "service_account"}), \
         patch.object(sr.httpx, "Client", _FakeClient):
        return fn()


def test_creates_missing_tab_and_verifies(monkeypatch):
    ok, msg = _run(lambda: create_sheet_tab("Розклад звітів"), monkeypatch)
    assert ok, msg
    assert "створено вкладку «Розклад звітів»" in msg
    assert "перевірено перечитуванням" in msg
    assert [m for m, _, _ in _FakeClient.calls] == ["GET", "POST", "GET"]
    post_url, payload = _FakeClient.calls[1][1], _FakeClient.calls[1][2]
    assert f"/spreadsheets/{DEFAULT_SHEET_ID}:batchUpdate" in post_url
    props = payload["requests"][0]["addSheet"]["properties"]
    assert props["title"] == "Розклад звітів"


def test_existing_tab_is_idempotent_no_write(monkeypatch):
    ok, msg = _run(lambda: create_sheet_tab("Аркуш1"), monkeypatch)
    assert ok and "уже існує" in msg
    assert [m for m, _, _ in _FakeClient.calls] == ["GET"]


def test_unknown_file_and_bad_title_refused_before_http(monkeypatch):
    ok, msg = _run(lambda: create_sheet_tab("Нова", file="чужий файл"),
                   monkeypatch)
    assert not ok and "не дозволений" in msg
    assert _FakeClient.calls == []
    for bad in ("", "  ", "A!B", "x" * 101, "'Аркуш'"):
        ok, msg = _run(lambda: create_sheet_tab(bad), monkeypatch)
        assert not ok
        assert _FakeClient.calls == []


def test_unverified_creation_reported_honestly(monkeypatch):
    def fn():
        _FakeClient.hide_created = True
        return create_sheet_tab("Розклад звітів")
    ok, msg = _run(fn, monkeypatch)
    assert not ok and "НЕ підтвердилося" in msg


def test_chat_tool_dispatch_and_write_registry():
    from core.chat_tools import TOOLS, WRITE_TOOLS, _run_inner
    assert "create_sheet_tab" in {t["function"]["name"] for t in TOOLS}
    assert "create_sheet_tab" in WRITE_TOOLS
    with patch("core.sheet_results.create_sheet_tab",
               return_value=(True, "створено")) as create:
        out = _run_inner("create_sheet_tab",
                         {"tab": "Розклад звітів", "file": "головна"})
    assert create.called and out == "створено"
