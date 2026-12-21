"""Tests for the allowlisted `file` parameter of the sheet tools.

17 Dec 2026 case: edit_sheet/read_rows could only reach the main sheet,
so the separate paper-portfolio file was physically unreachable. The
model now passes a file NAME from a fixed allowlist; IDs stay in code /
env, anything else (including a raw ID) is refused before any HTTP.
All HTTP and Google credentials are mocked -- no live calls.
"""
import re
import sys
import types
from unittest.mock import patch
from urllib.parse import unquote

import core.sheet_results as sr
from core.sheet_results import append_rows, edit_sheet, read_rows, resolve_sheet_file
from core.sheet_thresholds import DEFAULT_SHEET_ID


class _Resp:
    def __init__(self, status_code=200, values=None):
        self.status_code = status_code
        self.text = ""
        self._values = values

    def json(self):
        return {"values": self._values or []}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class _FakeClient:
    """Captures calls and simulates a grid: PUT writes at the range in
    the URL, GET returns the requested range cut from the grid (so the
    whole-tab re-read sees the edit in place), unless get_values
    overrides what every GET returns."""
    calls = []
    stored = None
    get_values = None
    grid = {}

    def __init__(self, *a, **kw):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    @staticmethod
    def _range_of(url):
        rng = unquote(url).split("/values/")[-1].split("?")[0]
        rng = rng.split("!", 1)[-1]
        m = re.match(r"^([A-Z]+)(\d+)(?::([A-Z]+)(\d+))?$", rng)
        col = lambda s: __import__("functools").reduce(
            lambda n, ch: n * 26 + ord(ch) - 64, s, 0)
        c1, r1 = col(m.group(1)), int(m.group(2))
        c2 = col(m.group(3)) if m.group(3) else c1
        r2 = int(m.group(4)) if m.group(4) else r1
        return c1, r1, c2, r2

    def put(self, url, headers=None, json=None):
        type(self).calls.append(("PUT", url, json))
        type(self).stored = (json or {}).get("values")
        c1, r1, _, _ = self._range_of(url)
        for i, row in enumerate(type(self).stored or []):
            for j, cell in enumerate(row):
                type(self).grid[(r1 + i, c1 + j)] = cell
        return _Resp(200)

    def post(self, url, headers=None, json=None):
        type(self).calls.append(("POST", url, json))
        return _Resp(200)

    def get(self, url, headers=None):
        type(self).calls.append(("GET", url, None))
        if type(self).get_values is not None:
            return _Resp(200, type(self).get_values)
        # Header row exists before any write and survives it, like a
        # real tab; without this the before/after whole-tab reads
        # would differ outside the edited range.
        grid = {(1, 1): "Дата", (1, 2): "Компанія"}
        grid.update(type(self).grid)
        c1, r1, c2, r2 = self._range_of(url)
        last_row = max(r for r, _ in grid)
        values = []
        for r in range(r1, min(r2, last_row) + 1):
            row = [grid.get((r, c), "")
                   for c in range(c1, c2 + 1)]
            while row and row[-1] == "":
                row.pop()
            values.append(row)
        return _Resp(200, values)


def _fake_google_modules():
    mods = {}
    for name in ("google", "google.auth", "google.auth.transport",
                 "google.auth.transport.requests", "google.oauth2",
                 "google.oauth2.service_account"):
        mods[name] = types.ModuleType(name)

    class _Creds:
        token = "tok"

        @classmethod
        def from_service_account_info(cls, info, scopes=None):
            return cls()

        def refresh(self, request):
            pass

    mods["google.auth.transport.requests"].Request = object
    mods["google.oauth2.service_account"].Credentials = _Creds
    return mods


def _run_mocked(fn, monkeypatch):
    _FakeClient.calls = []
    _FakeClient.stored = None
    _FakeClient.get_values = None
    _FakeClient.grid = {}
    monkeypatch.delenv("BUFFETT_SHEET_ID", raising=False)
    monkeypatch.delenv("PAPER_PORTFOLIO_SHEET_ID", raising=False)
    monkeypatch.delenv("NET_NET_SHEET_ID", raising=False)
    with patch.dict(sys.modules, _fake_google_modules()), \
         patch("core.sheet_thresholds._credentials_info",
               return_value={"type": "service_account"}), \
         patch.object(sr.httpx, "Client", _FakeClient):
        return fn()


# ------------------------------------------------------------ allowlist

def test_resolve_defaults_to_main():
    for file in (None, "", "головна", "Головна таблиця", "main"):
        name, sheet_id, error = resolve_sheet_file(file)
        assert (name, error) == ("головна", "")
        assert sheet_id == DEFAULT_SHEET_ID


def test_resolve_paper_by_name_and_full_title():
    for file in ("паперовий портфель", "Паперовий",
                 "Паперовий портфель — тіньові інвестиції"):
        name, sheet_id, error = resolve_sheet_file(file)
        assert (name, error) == ("паперовий портфель", "")
        assert sheet_id == sr.PAPER_SHEET_ID


def test_resolve_net_net_by_name_and_full_title(monkeypatch):
    monkeypatch.delenv("NET_NET_SHEET_ID", raising=False)
    for file in ("net-net", "net net", "нет-нет",
                 "Net-net — ранній Баффет"):
        name, sheet_id, error = resolve_sheet_file(file)
        assert (name, error) == ("net-net", "")
        assert sheet_id == sr.NET_NET_SHEET_ID


def test_resolve_refuses_unknown_and_raw_id():
    for file in ("інший файл", sr.PAPER_SHEET_ID, sr.NET_NET_SHEET_ID,
                 DEFAULT_SHEET_ID,
                 "https://docs.google.com/spreadsheets/d/x"):
        name, sheet_id, error = resolve_sheet_file(file)
        assert name is None and sheet_id is None
        assert "не дозволений" in error and "паперовий портфель" in error
        assert "net-net" in error


def test_resolve_env_overrides_id_not_name(monkeypatch):
    monkeypatch.setenv("PAPER_PORTFOLIO_SHEET_ID", "env-paper-id")
    assert resolve_sheet_file("паперовий портфель")[1] == "env-paper-id"
    # The env ID itself is still not a name the model may pass.
    assert resolve_sheet_file("env-paper-id")[2]
    monkeypatch.setenv("NET_NET_SHEET_ID", "env-net-net-id")
    assert resolve_sheet_file("net-net")[1] == "env-net-net-id"
    assert resolve_sheet_file("env-net-net-id")[2]


# ------------------------------------------------------------ edit_sheet

def test_edit_paper_portfolio_by_name(monkeypatch):
    ok, msg = _run_mocked(
        lambda: edit_sheet("Аркуш1", "L1:P1",
                           [["Умова виходу", "Дата перегляду", "Статус",
                             "Ціна і дата виходу", "Урок"]],
                           file="паперовий портфель"), monkeypatch)
    assert ok, msg
    assert "паперовий портфель" in msg and "перечитано" in msg
    urls = [unquote(u) for _, u, _ in _FakeClient.calls]
    # Whole tab read before AND after the write, not just the range.
    assert [m for m, _, _ in _FakeClient.calls] == ["GET", "PUT", "GET"]
    assert all(f"/spreadsheets/{sr.PAPER_SHEET_ID}/" in u for u in urls)
    assert "Аркуш1!A1:Z200" in urls[0]
    assert "Аркуш1!L1:P1" in urls[1]
    assert "Аркуш1!A1:Z200" in urls[2]


def test_edit_without_file_is_main_as_before(monkeypatch):
    ok, msg = _run_mocked(
        lambda: edit_sheet("Аркуш1", "B12", [["x"]]), monkeypatch)
    assert ok, msg
    urls = [u for _, u, _ in _FakeClient.calls]
    assert all(f"/spreadsheets/{DEFAULT_SHEET_ID}/" in u for u in urls)


def test_edit_unknown_file_refused_before_http(monkeypatch):
    ok, msg = _run_mocked(
        lambda: edit_sheet("Аркуш1", "B12", [["x"]], file="чужий файл"),
        monkeypatch)
    assert not ok and "не дозволений" in msg
    assert _FakeClient.calls == []


def test_edit_formula_refused_in_paper_file_too(monkeypatch):
    ok, msg = _run_mocked(
        lambda: edit_sheet("Аркуш1", "L2", [["=SUM(A1:A9)"]],
                           file="паперовий портфель"), monkeypatch)
    assert not ok and "формули" in msg
    assert _FakeClient.calls == []


def test_edit_reread_mismatch_reported_honestly(monkeypatch):
    _FakeClient.calls = []
    _FakeClient.stored = None
    _FakeClient.get_values = [["інше значення"]]
    monkeypatch.delenv("PAPER_PORTFOLIO_SHEET_ID", raising=False)
    with patch.dict(sys.modules, _fake_google_modules()), \
         patch("core.sheet_thresholds._credentials_info",
               return_value={"type": "service_account"}), \
         patch.object(sr.httpx, "Client", _FakeClient):
        ok, msg = edit_sheet("Аркуш1", "L1", [["Статус"]],
                             file="паперовий портфель")
    assert not ok and "НЕ підтвердився" in msg
    assert "паперовий портфель" in msg


# ------------------------------------------------------------ read_rows

def test_read_paper_portfolio_wide_default_tab(monkeypatch):
    _FakeClient.calls = []
    _FakeClient.stored = None
    _FakeClient.get_values = [["Дата", "Компанія"] + [""] * 9
                              + ["Умова виходу"]]
    monkeypatch.delenv("PAPER_PORTFOLIO_SHEET_ID", raising=False)
    with patch.dict(sys.modules, _fake_google_modules()), \
         patch("core.sheet_thresholds._credentials_info",
               return_value={"type": "service_account"}), \
         patch.object(sr.httpx, "Client", _FakeClient):
        ok, text = read_rows(file="паперовий портфель")
    assert ok and "Умова виходу" in text
    url = unquote(_FakeClient.calls[0][1])
    assert f"/spreadsheets/{sr.PAPER_SHEET_ID}/" in url
    assert "Аркуш1!A1:Z200" in url


def test_read_default_is_screening_tab_of_net_net(monkeypatch):
    ok, text = _run_mocked(lambda: read_rows(), monkeypatch)
    assert ok
    url = unquote(_FakeClient.calls[0][1])
    assert f"/spreadsheets/{sr.NET_NET_SHEET_ID}/" in url
    assert "Відсів агента!A1:Z200" in url


def test_read_explicit_main_is_screening_tab_of_main(monkeypatch):
    ok, text = _run_mocked(lambda: read_rows(file="головна"), monkeypatch)
    assert ok
    url = unquote(_FakeClient.calls[0][1])
    assert f"/spreadsheets/{DEFAULT_SHEET_ID}/" in url
    assert "Відсів агента!A1:I200" in url


def test_append_screening_writes_net_net_file(monkeypatch):
    ok, msg = _run_mocked(
        lambda: append_rows([["2026-12-21", "TEST CO", "0000.T"]]),
        monkeypatch)
    assert ok, msg
    assert "net-net" in msg
    method, url, _ = _FakeClient.calls[0]
    assert method == "POST"
    assert f"/spreadsheets/{sr.NET_NET_SHEET_ID}/" in unquote(url)
    assert "Відсів агента!A1:I1:append" in unquote(url)


def test_read_unknown_file_refused_before_http(monkeypatch):
    ok, msg = _run_mocked(lambda: read_rows(file=sr.PAPER_SHEET_ID),
                          monkeypatch)
    assert not ok and "не дозволений" in msg
    assert _FakeClient.calls == []


# ------------------------------------------------------------ chat tools

def test_chat_tool_schemas_offer_only_allowlisted_names():
    from core.chat_tools import TOOLS
    by_name = {t["function"]["name"]: t["function"] for t in TOOLS}
    for tool in ("edit_sheet", "read_screening_sheet"):
        enum = by_name[tool]["parameters"]["properties"]["file"]["enum"]
        assert enum == ["головна", "паперовий портфель", "net-net"]


def test_chat_tool_dispatch_passes_file():
    from core.chat_tools import _run_inner
    with patch("core.sheet_results.edit_sheet",
               return_value=(True, "ok")) as edit:
        _run_inner("edit_sheet", {"tab": "Аркуш1", "range_a1": "L1",
                                  "values": [["Статус"]],
                                  "file": "паперовий портфель"})
    edit.assert_called_once_with("Аркуш1", "L1", [["Статус"]],
                                 file="паперовий портфель")
    with patch("core.sheet_results.read_rows",
               return_value=(True, "rows")) as read:
        out = _run_inner("read_screening_sheet",
                         {"file": "паперовий портфель"})
    assert out == "rows"
    read.assert_called_once_with(file="паперовий портфель", tab=None)
