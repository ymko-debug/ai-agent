"""Tests: row numbers in reads + whole-tab verification in edit_sheet.

18 Dec 2026 case: read_rows returned rows without numbers, the model
lost the order while deleting two screening rows and reported
duplicates that were not in the tab; edit_sheet verified only the
edited range, so a stale row outside it stayed invisible. Reads now
carry «рядок N:» (empty rows shown), edit_sheet reads the whole tab
before and after and verifies the full content. All HTTP and Google
credentials are mocked -- no live calls, no keys.
"""
import re
import sys
import types
from unittest.mock import patch
from urllib.parse import unquote

import core.sheet_results as sr
from core.sheet_results import edit_sheet, read_rows


class _Resp:
    def __init__(self, status_code=200, values=None):
        self.status_code = status_code
        self.text = ""
        self._values = values

    def json(self):
        return {"values": self._values or []}


def _col(s):
    n = 0
    for ch in s:
        n = n * 26 + ord(ch) - 64
    return n


class _GridClient:
    """Fake Sheets API over an in-memory grid {(row, col): value}.

    PUT writes at the URL range; GET returns the URL range cut from
    the grid, trailing empty rows/cells trimmed like the real API.
    Hooks: mutate_after_put(grid) runs right after a PUT (simulate a
    change outside the range); corrupt_after_put replaces the edited
    cell so the re-read mismatches."""
    calls = []
    grid = {}
    mutate_after_put = None
    corrupt_after_put = False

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
        c1, r1 = _col(m.group(1)), int(m.group(2))
        c2 = _col(m.group(3)) if m.group(3) else c1
        r2 = int(m.group(4)) if m.group(4) else r1
        return c1, r1, c2, r2

    def put(self, url, headers=None, json=None):
        type(self).calls.append(("PUT", url))
        c1, r1, _, _ = self._range_of(url)
        for i, row in enumerate((json or {}).get("values") or []):
            for j, cell in enumerate(row):
                type(self).grid[(r1 + i, c1 + j)] = cell
        if type(self).corrupt_after_put:
            type(self).grid[(r1, c1)] = "не те значення"
        if type(self).mutate_after_put:
            type(self).mutate_after_put(type(self).grid)
        return _Resp(200)

    def get(self, url, headers=None):
        type(self).calls.append(("GET", url))
        c1, r1, c2, r2 = self._range_of(url)
        if not type(self).grid:
            return _Resp(200, [])
        last_row = max(r for r, _ in type(self).grid)
        values = []
        for r in range(r1, min(r2, last_row) + 1):
            row = [type(self).grid.get((r, c), "")
                   for c in range(c1, c2 + 1)]
            while row and row[-1] == "":
                row.pop()
            values.append(row)
        while values and not any(values[-1]):
            values.pop()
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


def _run(fn, monkeypatch, grid=None):
    _GridClient.calls = []
    _GridClient.grid = dict(grid or {})
    _GridClient.mutate_after_put = None
    _GridClient.corrupt_after_put = False
    monkeypatch.delenv("BUFFETT_SHEET_ID", raising=False)
    monkeypatch.delenv("PAPER_PORTFOLIO_SHEET_ID", raising=False)
    with patch.dict(sys.modules, _fake_google_modules()), \
         patch("core.sheet_thresholds._credentials_info",
               return_value={"type": "service_account"}), \
         patch.object(sr.httpx, "Client", _GridClient):
        return fn()


SCREENING = {
    (1, 1): "Дата", (1, 2): "Компанія",
    (2, 1): "2026-12-15", (2, 2): "MOMO Inc.",
    # row 3 empty on purpose: numbering must not shift below it
    (4, 1): "2026-12-18", (4, 2): "SOMAR CORPORATION",
    (5, 1): "2026-12-18", (5, 2): "Home Position Co.,Ltd",
}


# ------------------------------------------------------------ read_rows

def test_read_rows_carry_real_row_numbers(monkeypatch):
    ok, text = _run(lambda: read_rows(), monkeypatch, SCREENING)
    assert ok
    lines = text.splitlines()
    assert lines[0] == "рядок 1: Дата | Компанія"
    assert lines[1] == "рядок 2: 2026-12-15 | MOMO Inc."
    assert lines[2] == "рядок 3: (порожній)"
    assert lines[3] == "рядок 4: 2026-12-18 | SOMAR CORPORATION"
    assert lines[4].startswith("рядок 5: ")


def test_read_paper_portfolio_numbered_too(monkeypatch):
    grid = {(1, 1): "Дата", (1, 12): "Умова виходу",
            (2, 1): "16.12.2026", (2, 2): "Lululemon"}
    ok, text = _run(lambda: read_rows(file="паперовий портфель"),
                    monkeypatch, grid)
    assert ok
    assert "рядок 1: " in text and "Умова виходу" in text
    assert "рядок 2: 16.12.2026 | Lululemon" in text


def test_numbered_rows_helper():
    assert sr._numbered_rows([["a"], [], ["", ""], ["b", "c"]]) == (
        "рядок 1: a\nрядок 2: (порожній)\n"
        "рядок 3: (порожній)\nрядок 4: b | c")


# ------------------------------------------------------------ edit_sheet

def test_edit_reads_whole_tab_before_and_after(monkeypatch):
    ok, msg = _run(
        lambda: edit_sheet("Відсів агента", "A4:B4",
                           [["2026-12-18", "SOMAR CORPORATION"]]),
        monkeypatch, SCREENING)
    assert ok, msg
    methods = [m for m, _ in _GridClient.calls]
    assert methods == ["GET", "PUT", "GET"]
    urls = [unquote(u) for _, u in _GridClient.calls]
    assert "Відсів агента!A1:Z200" in urls[0]
    assert "Відсів агента!A4:B4" in urls[1]
    assert "Відсів агента!A1:Z200" in urls[2]
    assert "ЦІЛУ вкладку" in msg and "поза діапазоном без змін" in msg
    # The whole tab is shown with numbers, stale rows included.
    assert "рядок 5: 2026-12-18 | Home Position Co.,Ltd" in msg
    assert "рядок 3: (порожній)" in msg


def test_edit_stale_row_outside_range_is_visible(monkeypatch):
    # The 18 Dec failure shape: a duplicate sits below the edited
    # block. Range-only verification hid it; the result must show it.
    grid = dict(SCREENING)
    grid[(6, 1)] = "2026-12-18"
    grid[(6, 2)] = "Home Position Co.,Ltd"  # stale duplicate
    ok, msg = _run(
        lambda: edit_sheet("Відсів агента", "A4:B5",
                           [["2026-12-18", "SOMAR CORPORATION"],
                            ["2026-12-18", "Home Position Co.,Ltd"]]),
        monkeypatch, grid)
    assert ok, msg
    assert msg.count("Home Position") == 2
    assert "рядок 6: " in msg


def test_edit_mismatch_in_whole_tab_reported_honestly(monkeypatch):
    def fn():
        _GridClient.corrupt_after_put = True
        return edit_sheet("Відсів агента", "B4", [["SOMAR"]])
    ok, msg = _run(fn, monkeypatch, SCREENING)
    assert not ok and "НЕ підтвердився" in msg


def test_edit_change_outside_range_reported_with_row(monkeypatch):
    def fn():
        _GridClient.mutate_after_put = (
            lambda g: g.__setitem__((2, 2), "підмінено збоку"))
        return edit_sheet("Відсів агента", "B4", [["SOMAR"]])
    ok, msg = _run(fn, monkeypatch, SCREENING)
    assert not ok and "НЕ підтвердився чисто" in msg
    assert "рядок 2" in msg


def test_edit_beyond_z200_widens_whole_tab_read(monkeypatch):
    ok, msg = _run(lambda: edit_sheet("Аркуш1", "AA250", [["x"]]),
                   monkeypatch, {(1, 1): "Дата"})
    assert ok, msg
    urls = [unquote(u) for _, u in _GridClient.calls]
    assert "Аркуш1!A1:AA250" in urls[0]
    assert "Аркуш1!A1:AA250" in urls[2]


def test_edit_refused_before_http_still(monkeypatch):
    ok, msg = _run(
        lambda: edit_sheet("Відсів агента", "B4", [["=SUM(A1:A9)"]]),
        monkeypatch, SCREENING)
    assert not ok and "формули" in msg
    assert _GridClient.calls == []


# ------------------------------------------------------------ callers

def test_background_parser_strips_row_numbers():
    # _collect parses read_rows text; the «рядок N:» prefix must not
    # land in the date cell or shift the company column.
    import inspect

    import core.background as bg
    src = inspect.getsource(bg._collect)
    assert r"^рядок \d+: " in src and "(порожній)" in src


def test_tool_descriptions_say_row_numbers_and_whole_tab():
    from core.chat_tools import TOOLS
    by_name = {t["function"]["name"]: t["function"] for t in TOOLS}
    assert "рядок 15" in by_name["read_screening_sheet"]["description"]
    assert "WHOLE tab" in by_name["edit_sheet"]["description"]
