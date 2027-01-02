"""Write screening results and NCAV blocks in Ruslana's sheets.

Writes go through bounded tools only: appends to "Відсів агента", NCAV
blocks on the main tab, and edit_sheet for one small explicit range
(validated, no formulas, verified on a re-read of the WHOLE tab: the
edited range cell by cell and everything outside it unchanged).
read_rows shows every row with its real sheet row number, empty rows
included, so the model never guesses row order (18 Dec 2026: without
numbers it hallucinated duplicates that were not in the tab).
edit_sheet and read_rows take an optional file NAME from a fixed allowlist (main
sheet, paper portfolio, net-net); screening «Відсів агента» lives in the
net-net file, so append_rows and read_rows() with no file target it; the model never passes a raw
spreadsheet ID, so a mistake cannot reach any other file. Same service
account env GOOGLE_SERVICE_ACCOUNT_JSON, shared as Editor on each
allowed file. Failure is reported honestly to the user; the chat
report is delivered regardless.
"""
from __future__ import annotations
import json, logging, os, re
from datetime import date
from typing import Optional
import httpx
logger = logging.getLogger(__name__)
RESULTS_TAB = "Відсів агента"
HEADER = ["Дата","Компанія","Тікер","Ціна","P/E","Збиткові роки","Вердикт","Біда зовні/всередині","Джерело"]

# Allowlist of files the sheet tools may touch, by NAME. The model passes
# a name, never a spreadsheet ID: IDs live here / in env only, so an
# invented or copied ID is refused instead of opening a new file to
# writes. Adding a file is a code change with Ruslana's word.
MAIN_FILE = "головна"
PAPER_FILE = "паперовий портфель"
NET_NET_FILE = "net-net"
PAPER_SHEET_ID = "1_0tBL44o9tevTLsCQpT3ZigD4n5dKxlrWPOZFqd8sGM"
NET_NET_SHEET_ID = "1O1W72wfiIC4B1mTqCqXZ38WuJ4Wu8HvauaH0A9h1Ca0"
PAPER_TAB = "Аркуш1"
_FILE_ALIASES = {
    "": MAIN_FILE,
    "головна": MAIN_FILE,
    "головна таблиця": MAIN_FILE,
    "main": MAIN_FILE,
    "паперовий портфель": PAPER_FILE,
    "паперовий": PAPER_FILE,
    "паперовий портфель — тіньові інвестиції": PAPER_FILE,
    "паперовий портфель - тіньові інвестиції": PAPER_FILE,
    "paper": PAPER_FILE,
    "paper portfolio": PAPER_FILE,
    "net-net": NET_NET_FILE,
    "net net": NET_NET_FILE,
    "нет-нет": NET_NET_FILE,
    "net-net — ранній баффет": NET_NET_FILE,
    "net-net - ранній баффет": NET_NET_FILE,
}


def resolve_sheet_file(file=None):
    """(canonical name, spreadsheet ID, error) for an allowlisted file.

    No file (or an empty one) means the main sheet, as before. Anything
    outside the allowlist -- including a raw spreadsheet ID -- is
    refused with the allowed names, and nothing is read or written."""
    key = " ".join(str(file or "").strip().lower().split())
    name = _FILE_ALIASES.get(key)
    if name is None:
        return None, None, (f"файл {file!r} не дозволений. Дозволені тільки: "
                            f"«{MAIN_FILE}» (за замовчуванням), "
                            f"«{PAPER_FILE}» і «{NET_NET_FILE}». "
                            f"Передай назву, не ID.")
    if name == NET_NET_FILE:
        return name, os.environ.get("NET_NET_SHEET_ID",
                                    NET_NET_SHEET_ID), ""
    if name == PAPER_FILE:
        return name, os.environ.get("PAPER_PORTFOLIO_SHEET_ID",
                                    PAPER_SHEET_ID), ""
    from core.sheet_thresholds import DEFAULT_SHEET_ID
    return name, os.environ.get("BUFFETT_SHEET_ID", DEFAULT_SHEET_ID), ""
_JSON_RE = re.compile(r"```json\s*(\[.*?\])\s*```", re.DOTALL)

def parse_result_rows(answer: str, today: Optional[str] = None) -> list[list[str]]:
    """Extract structured rows from the model's trailing JSON block."""
    m = _JSON_RE.search(answer or "")
    if not m:
        return []
    try:
        items = json.loads(m.group(1))
    except json.JSONDecodeError:
        return []
    rows = []
    for it in items if isinstance(items, list) else []:
        if not isinstance(it, dict) or not it.get("company"):
            continue
        rows.append([today or date.today().isoformat(),
                     str(it.get("company","")), str(it.get("ticker","")),
                     str(it.get("price","нема даних")), str(it.get("pe","нема даних")),
                     str(it.get("loss_years","нема даних")), str(it.get("verdict","")),
                     str(it.get("trouble","")), str(it.get("source",""))])
    return rows

def strip_json_block(answer: str) -> str:
    return _JSON_RE.sub("", answer or "").rstrip()

def append_rows(rows: list[list[str]]) -> tuple[bool, str]:
    """Append screening rows to RESULTS_TAB of the net-net file only
    (screening lives there since 18 Dec 2026; the main file keeps
    thresholds and NCAV blocks). Returns (ok, honest message)."""
    if not rows:
        return False, "структурованих рядків у відповіді не знайдено"
    from core.sheet_thresholds import _credentials_info
    info = _credentials_info()
    if info is None:
        return False, "немає GOOGLE_SERVICE_ACCOUNT_JSON"
    _, sheet_id, _ = resolve_sheet_file(NET_NET_FILE)
    try:
        from google.auth.transport.requests import Request
        from google.oauth2 import service_account
        creds = service_account.Credentials.from_service_account_info(
            info, scopes=["https://www.googleapis.com/auth/spreadsheets"])
        creds.refresh(Request())
        from urllib.parse import quote
        rng = quote(f"{RESULTS_TAB}!A1:I1", safe="")
        url = (f"https://sheets.googleapis.com/v4/spreadsheets/{sheet_id}"
               f"/values/{rng}:append?valueInputOption=USER_ENTERED&insertDataOption=INSERT_ROWS")
        proxy = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
        verify = os.environ.get("SSL_CERT_FILE") or True
        with httpx.Client(trust_env=False, proxy=proxy, verify=verify, timeout=20) as c:
            resp = c.post(url, headers={"Authorization": f"Bearer {creds.token}"},
                          json={"values": rows})
        resp.raise_for_status()
    except Exception as exc:
        logger.warning("gate-check sheet append failed: %s", exc)
        return False, str(exc)[:200]
    return True, (f"записано {len(rows)} рядків у вкладку «{RESULTS_TAB}» "
                  f"файла «{NET_NET_FILE}»")

def _numbered_rows(values) -> str:
    """Tab values as text, every line prefixed with its sheet row
    number («рядок 15: …»). Empty rows are shown as «(порожній)»
    instead of a blank line, so counting lines can never shift the
    numbers of the rows below them."""
    lines = []
    for i, row in enumerate(values, start=1):
        text = " | ".join(str(x) for x in row)
        if text.strip(" |"):
            lines.append(f"рядок {i}: {text}")
        else:
            lines.append(f"рядок {i}: (порожній)")
    return "\n".join(lines)


def read_rows(file=None, tab=None) -> tuple[bool, str]:
    """Read rows of a tab in an allowlisted file.

    No file means the screening tab of the net-net file (where
    «Відсів агента» lives), read wide A1:Z200 for its extra columns.
    file="головна" reads the main file's RESULTS_TAB A1:I200 as before.
    file="паперовий портфель" reads that file's «Аркуш1» wider
    (A1:Z200) so the journal columns past I are visible for verifying
    edits; an explicit tab is read wide too. Every line carries its
    real sheet row number. Returns (ok, text table
    or honest error); a file outside the allowlist is refused."""
    name, sheet_id, error = resolve_sheet_file(file or NET_NET_FILE)
    if error:
        return False, error
    if tab is not None and (not isinstance(tab, str) or not tab.strip()
                            or "!" in tab):
        return False, "не вказано вкладку"
    tab = tab.strip() if isinstance(tab, str) and tab.strip() else (
        PAPER_TAB if name == PAPER_FILE else RESULTS_TAB)
    wide = name in (PAPER_FILE, NET_NET_FILE) or tab != RESULTS_TAB
    from core.sheet_thresholds import _credentials_info
    info = _credentials_info()
    if info is None:
        return False, "немає GOOGLE_SERVICE_ACCOUNT_JSON"
    try:
        from google.auth.transport.requests import Request
        from google.oauth2 import service_account
        creds = service_account.Credentials.from_service_account_info(
            info, scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"])
        creds.refresh(Request())
        from urllib.parse import quote
        rng = quote(f"{tab}!A1:{'Z' if wide else 'I'}200", safe="")
        url = f"https://sheets.googleapis.com/v4/spreadsheets/{sheet_id}/values/{rng}"
        proxy = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
        with httpx.Client(timeout=20, proxy=proxy) as c:
            r = c.get(url, headers={"Authorization": f"Bearer {creds.token}"})
        if r.status_code != 200:
            return False, f"Sheets API {r.status_code}"
        values = r.json().get("values", [])
        if not values:
            return True, "Вкладка порожня."
        return True, _numbered_rows(values)
    except Exception as e:
        logger.warning("sheet read failed: %s", e)
        return False, str(e)[:200]


_TAB_TITLE_FORBIDDEN = set("[]:*?/\\!")


def _validate_tab_title(tab) -> str:
    """Error message, or '' for a title Sheets will accept as a tab.

    Bounded like edit_sheet: one plain title, no range syntax, so the
    model can create exactly the named tab and nothing else."""
    if not isinstance(tab, str) or not tab.strip():
        return "не вказано назву вкладки"
    title = tab.strip()
    if len(title) > 100:
        return "назва вкладки довша за 100 символів"
    bad = sorted(set(title) & _TAB_TITLE_FORBIDDEN)
    if bad:
        return ("назва вкладки не може містити символи "
                + " ".join(bad))
    if title.startswith("'") or title.endswith("'"):
        return "назва вкладки не може починатися чи закінчуватися на '"
    return ""


def _tab_properties(client, sheet_id, headers):
    """[(title, index)] of the file's tabs, or None on API failure."""
    url = (f"https://sheets.googleapis.com/v4/spreadsheets/{sheet_id}"
           "?fields=sheets.properties(sheetId,title,index)")
    r = client.get(url, headers=headers)
    if r.status_code != 200:
        return None
    out = []
    for sh in r.json().get("sheets", []):
        props = sh.get("properties", {})
        out.append((props.get("title", ""), props.get("index")))
    return out


def create_sheet_tab(tab, file=None):
    """Create one tab in an allowlisted file if it does not exist yet.

    2 Jan 2027: «Розклад звітів» did not exist, edit_sheet/read_rows
    got Sheets API 400, and no tool could create the tab, so the task
    stopped for a human. Idempotent: an existing tab is reported as
    already there, nothing is written. Success only after re-reading
    the tab list and finding the title in it. Fill the new tab with
    edit_sheet (its whole-tab verification then applies as usual)."""
    error = _validate_tab_title(tab)
    if error:
        return False, error
    title = tab.strip()
    name, sheet_id, error = resolve_sheet_file(file)
    if error:
        return False, error
    from core.sheet_thresholds import _credentials_info
    info = _credentials_info()
    if info is None:
        return False, "немає GOOGLE_SERVICE_ACCOUNT_JSON"
    try:
        from google.auth.transport.requests import Request
        from google.oauth2 import service_account
        creds = service_account.Credentials.from_service_account_info(
            info, scopes=["https://www.googleapis.com/auth/spreadsheets"])
        creds.refresh(Request())
        headers = {"Authorization": f"Bearer {creds.token}"}
        proxy = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
        with httpx.Client(timeout=20, proxy=proxy) as c:
            tabs = _tab_properties(c, sheet_id, headers)
            if tabs is None:
                return False, (f"не створюю: список вкладок файла «{name}» "
                               "не прочитався. Скажи Руслані чесно.")
            for existing, index in tabs:
                if existing == title:
                    return True, (f"вкладка «{title}» у файлі «{name}» уже "
                                  f"існує (позиція {index}), нічого не "
                                  "створював, перевірено списком вкладок")
            url = (f"https://sheets.googleapis.com/v4/spreadsheets/"
                   f"{sheet_id}:batchUpdate")
            r = c.post(url, headers=headers, json={"requests": [
                {"addSheet": {"properties": {
                    "title": title,
                    "gridProperties": {"rowCount": 1000,
                                       "columnCount": 26}}}}]})
            if r.status_code != 200:
                return False, f"Sheets API {r.status_code}: {r.text[:200]}"
            tabs = _tab_properties(c, sheet_id, headers)
        if tabs is None:
            return False, (f"створення вкладки «{title}» у файлі «{name}» "
                           "НЕ підтвердилося: список вкладок не "
                           "перечитався. Скажи Руслані чесно.")
        for existing, index in tabs:
            if existing == title:
                return True, (f"створено вкладку «{title}» у файлі «{name}» "
                              f"(позиція {index}), перевірено перечитуванням "
                              "списку вкладок. Тепер заповни її через "
                              "edit_sheet і покажи read-back.")
        return False, (f"створення вкладки «{title}» у файлі «{name}» НЕ "
                       "підтвердилося: у перечитаному списку вкладок її "
                       "нема. Скажи Руслані чесно.")
    except Exception as e:
        logger.warning("sheet tab create failed: %s", e)
        return False, str(e)[:200]


NCAV_TAB = "Аркуш1"
# Country sections on the NCAV tab, in sheet order. A block belongs under
# its section header; the legend always stays last.
_SECTIONS = ("США", "КИТАЙ", "ЯПОНІЯ")
_LEGEND_PREFIX = "ЛЕГЕНДА"

def _section_for_ticker(ticker: str) -> str:
    t = (ticker or "").upper()
    if t.endswith(".T"):
        return "ЯПОНІЯ"
    return "США"

def _cell(row, i=0) -> str:
    return str(row[i]).strip() if row and len(row) > i and row[i] is not None else ""

def _is_section_row(row) -> bool:
    return _cell(row) in _SECTIONS or _cell(row).startswith(_LEGEND_PREFIX)

def _find_block(rows, company: str):
    """(start, end) 0-based, end exclusive, of the block whose title
    contains company; a block runs until the first empty row."""
    needle = (company or "").strip().lower()
    for i, row in enumerate(rows):
        if needle and needle in _cell(row).lower() and "(" in _cell(row):
            end = i + 1
            while end < len(rows) and any(_cell(rows[end], j) for j in range(3)):
                end += 1
            return i, end
    return None

def _section_range(rows, section: str):
    """(header_row, end_row) of a section, or None if absent. End is the
    next section/legend header or the last non-empty row + 1."""
    for i, row in enumerate(rows):
        if _cell(row) == section:
            end = len(rows)
            for j in range(i + 1, len(rows)):
                if _is_section_row(rows[j]):
                    end = j
                    break
            while end > i + 1 and not any(_cell(rows[end - 1], k) for k in range(3)):
                end -= 1
            return i, end
    return None

def _insertion_row(rows, section: str) -> int:
    """Row index where a new block for section goes: end of the section,
    or just before the legend when the section does not exist yet
    (caller then writes the section header first)."""
    rng = _section_range(rows, section)
    if rng:
        return rng[1] + 1  # one blank row after the last block
    for i, row in enumerate(rows):
        if _cell(row).startswith(_LEGEND_PREFIX):
            return i
    return len(rows)

def _fix_block_labels(block, ticker: str):
    """Labels the price-watch parser (core.sheet_thresholds) reads:
    'Макс. ціна за Гремом (2/3 NCAV), ¥'. The old 'Межа купівлі' label
    was invisible to it, so the company never entered the watchlist."""
    cur = "¥" if (ticker or "").upper().endswith(".T") else "$"
    out = []
    for row in block:
        row = list(row)
        if row and str(row[0]).startswith("Межа купівлі"):
            row[0] = f"Макс. ціна за Гремом (2/3 NCAV), {cur}"
        elif row and str(row[0]).startswith("NCAV на акцію") and "," not in str(row[0]):
            row[0] = f"NCAV на акцію, {cur}"
        elif row and str(row[0]) == "Ціна акції":
            row[0] = f"Ціна акції, {cur}"
        out.append(row)
    return out

def _ncav_api():
    """(sheet_id, token) or (None, error)."""
    from core.sheet_thresholds import _credentials_info, DEFAULT_SHEET_ID
    info = _credentials_info()
    if info is None:
        return None, "немає GOOGLE_SERVICE_ACCOUNT_JSON"
    from google.auth.transport.requests import Request
    from google.oauth2 import service_account
    creds = service_account.Credentials.from_service_account_info(
        info, scopes=["https://www.googleapis.com/auth/spreadsheets"])
    creds.refresh(Request())
    return (os.environ.get("BUFFETT_SHEET_ID", DEFAULT_SHEET_ID), creds.token), None

def _ncav_read(sheet_id, token):
    from urllib.parse import quote
    rng = quote(f"{NCAV_TAB}!A1:C1000", safe="")
    url = f"https://sheets.googleapis.com/v4/spreadsheets/{sheet_id}/values/{rng}"
    proxy = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
    with httpx.Client(timeout=20, proxy=proxy) as c:
        r = c.get(url, headers={"Authorization": f"Bearer {token}"})
    r.raise_for_status()
    return r.json().get("values", [])

def _ncav_sheet_gid(sheet_id, token):
    url = f"https://sheets.googleapis.com/v4/spreadsheets/{sheet_id}"
    proxy = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
    with httpx.Client(timeout=20, proxy=proxy) as c:
        r = c.get(url, headers={"Authorization": f"Bearer {token}"})
    r.raise_for_status()
    for sh in r.json().get("sheets", []):
        if sh["properties"]["title"] == NCAV_TAB:
            return sh["properties"]["sheetId"]
    raise RuntimeError(f"вкладки {NCAV_TAB} нема")

def _ncav_batch(sheet_id, token, requests):
    url = (f"https://sheets.googleapis.com/v4/spreadsheets/{sheet_id}"
           ":batchUpdate")
    proxy = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
    with httpx.Client(timeout=20, proxy=proxy) as c:
        r = c.post(url, headers={"Authorization": f"Bearer {token}"},
                   json={"requests": requests})
    if r.status_code != 200:
        raise RuntimeError(f"Sheets API {r.status_code}: {r.text[:200]}")

def _ncav_write(sheet_id, token, start_row, values):
    from urllib.parse import quote
    rng = quote(f"{NCAV_TAB}!A{start_row + 1}", safe="")
    url = (f"https://sheets.googleapis.com/v4/spreadsheets/{sheet_id}"
           f"/values/{rng}?valueInputOption=USER_ENTERED")
    proxy = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
    with httpx.Client(timeout=20, proxy=proxy) as c:
        r = c.put(url, headers={"Authorization": f"Bearer {token}"},
                  json={"values": values})
    if r.status_code != 200:
        raise RuntimeError(f"Sheets API {r.status_code}: {r.text[:200]}")

def _ensure_section(sheet_id, token, gid, rows, section):
    """Insert the section header before the legend if absent.
    Returns (rows, header_row)."""
    rng = _section_range(rows, section)
    if rng:
        return rows, rng[0]
    at = _insertion_row(rows, section)
    _ncav_batch(sheet_id, token, [{"insertDimension": {
        "range": {"sheetId": gid, "dimension": "ROWS",
                  "startIndex": at, "endIndex": at + 1},
        "inheritFromBefore": False}}])
    _ncav_write(sheet_id, token, at, [[section]])
    return _ncav_read(sheet_id, token), at

def append_ncav_block(company, ticker, price, shares_m, current_assets_m,
                      total_liabilities_m, source, note="",
                      business="", conclusion="", price_date=""):
    """Insert a net-net block into its country section (creating the
    section before the legend when needed), verify by re-reading.
    Never values:append at A1 — Sheets puts that after the intro rows,
    above the США section, which is how the first two Japan blocks
    landed at the top of the tab (16 Dec 2026)."""
    api, err = _ncav_api()
    if api is None:
        return False, err
    sheet_id, token = api
    try:
        ncav_m = float(current_assets_m) - float(total_liabilities_m)
        ncav_share = ncav_m / float(shares_m)
        ratio = float(price) / ncav_share if ncav_share else None
        verdict = "проходить" if ratio and ratio < 2/3 else "не проходить"
        block = [[f"{company} ({ticker})"],
                 ["Ціна / NCAV", f"{ratio:.3f}" if ratio else "нема даних", verdict]]
        if business:
            block.append(["Чим займається / як заробляє", business])
        block += [["Дата ціни", price_date or date.today().isoformat()],
                  ["Ціна акції", str(price)],
                  ["Акцій, млн", str(shares_m)],
                  ["Оборотні активи, млн", str(current_assets_m)],
                  ["Всього зобов'язань, млн", str(total_liabilities_m)],
                  ["NCAV на акцію", f"{ncav_share:.2f}"],
                  ["Межа купівлі (2/3 NCAV)", f"{ncav_share*2/3:.2f}"],
                  ["Джерело", source],
                  ["Примітка", note]]
        if conclusion:
            block.append(["Висновок", conclusion])
        block.append([])
        block = _fix_block_labels(block, ticker)
        section = _section_for_ticker(ticker)
        rows = _ncav_read(sheet_id, token)
        if _find_block(rows, company):
            return False, f"{company} уже є у вкладці, дубль не пишу"
        gid = _ncav_sheet_gid(sheet_id, token)
        rows, _ = _ensure_section(sheet_id, token, gid, rows, section)
        at = _insertion_row(rows, section)
        _ncav_batch(sheet_id, token, [{"insertDimension": {
            "range": {"sheetId": gid, "dimension": "ROWS",
                      "startIndex": at, "endIndex": at + len(block)},
            "inheritFromBefore": False}}])
        _ncav_write(sheet_id, token, at, block)
        after = _ncav_read(sheet_id, token)
        found = _find_block(after, company)
        sec = _section_range(after, section)
        if not found or not sec or not (sec[0] < found[0] < sec[1] + len(block)):
            return False, (f"{company}: запис НЕ підтвердився перечитуванням "
                           f"у розділі {section}. Скажи Руслані чесно.")
        return True, (f"{company}: ціна/NCAV {ratio:.2f}, {verdict}, "
                      f"межа купівлі {ncav_share*2/3:.2f}, розділ {section}, "
                      f"рядок {found[0] + 1}, перевірено перечитуванням")
    except Exception as e:
        logger.warning("ncav append failed: %s", e)
        return False, str(e)[:200]

def move_ncav_block(company, ticker=""):
    """Move an existing block into its country section with
    moveDimension (values and colours travel together), fix its labels
    for the price-watch parser, verify by re-reading."""
    api, err = _ncav_api()
    if api is None:
        return False, err
    sheet_id, token = api
    try:
        rows = _ncav_read(sheet_id, token)
        found = _find_block(rows, company)
        if not found:
            return False, f"блоку {company} у вкладці не знайдено"
        start, end = found
        title = _cell(rows[start])
        if not ticker:
            m = re.search(r"\(([^)]+)\)", title)
            ticker = m.group(1) if m else ""
        section = _section_for_ticker(ticker)
        sec = _section_range(rows, section)
        if sec and sec[0] < start < sec[1]:
            return True, f"{company} уже в розділі {section}, рядок {start + 1}"
        gid = _ncav_sheet_gid(sheet_id, token)
        rows, _ = _ensure_section(sheet_id, token, gid, rows, section)
        found = _find_block(rows, company)
        start, end = found
        dest = _insertion_row(rows, section)
        # moveDimension destinationIndex is counted before the move;
        # when moving down past the source, Sheets expects dest as-is.
        _ncav_batch(sheet_id, token, [{"moveDimension": {
            "source": {"sheetId": gid, "dimension": "ROWS",
                       "startIndex": start, "endIndex": end + 1},
            "destinationIndex": dest}}])
        after = _ncav_read(sheet_id, token)
        found = _find_block(after, company)
        if not found:
            return False, f"{company}: після пересування блок не знайдено"
        fixed = _fix_block_labels(after[found[0]:found[1]], ticker)
        if fixed != [list(r) for r in after[found[0]:found[1]]]:
            _ncav_write(sheet_id, token, found[0], fixed)
            after = _ncav_read(sheet_id, token)
            found = _find_block(after, company)
        sec = _section_range(after, section)
        if not sec or not (sec[0] < found[0]):
            return False, (f"{company}: пересування НЕ підтвердилося "
                           "перечитуванням. Скажи Руслані чесно.")
        return True, (f"{company} тепер у розділі {section}, "
                      f"рядок {found[0] + 1}, перевірено перечитуванням")
    except Exception as e:
        logger.warning("ncav move failed: %s", e)
        return False, str(e)[:200]


_A1_RANGE_RE = re.compile(r"^([A-Z]{1,3})([1-9][0-9]*)(?::([A-Z]{1,3})([1-9][0-9]*))?$")
_MAX_EDIT_ROWS, _MAX_EDIT_COLS, _MAX_EDIT_CELLS = 50, 20, 200


def _col_number(letters: str) -> int:
    n = 0
    for ch in letters:
        n = n * 26 + (ord(ch) - 64)
    return n


def _validate_edit(tab, range_a1, values) -> str:
    """Return an error message, or '' when the edit is small and explicit.

    One generic tool, but bounded: an explicit A1 range whose shape matches
    the values, at most 200 cells, and no formulas. A model mistake can then
    damage at most one small, named block -- never a whole tab, and never
    plant a formula through USER_ENTERED.
    """
    if not isinstance(tab, str) or not tab.strip() or "!" in tab:
        return "не вказано вкладку"
    m = _A1_RANGE_RE.match(str(range_a1).strip().upper())
    if not m:
        return f"діапазон має бути явним, як B12 або B12:D14, а не {range_a1!r}"
    c1, r1 = _col_number(m.group(1)), int(m.group(2))
    c2, r2 = (_col_number(m.group(3)), int(m.group(4))) if m.group(3) else (c1, r1)
    if c2 < c1 or r2 < r1:
        return "діапазон записаний навпаки"
    rows, cols = r2 - r1 + 1, c2 - c1 + 1
    if rows > _MAX_EDIT_ROWS or cols > _MAX_EDIT_COLS or rows * cols > _MAX_EDIT_CELLS:
        return (f"завелике редагування: {rows}x{cols}; межа "
                f"{_MAX_EDIT_ROWS} рядків, {_MAX_EDIT_COLS} стовпців, "
                f"{_MAX_EDIT_CELLS} клітинок за раз")
    if not isinstance(values, list) or len(values) != rows:
        return f"значень має бути рівно {rows} рядків під діапазон {range_a1}"
    for row in values:
        if not isinstance(row, list) or len(row) != cols:
            return f"кожен рядок має мати рівно {cols} клітинок під діапазон {range_a1}"
        for cell in row:
            if isinstance(cell, str) and cell.lstrip().startswith("="):
                return "формули через edit_sheet заборонені, тільки значення"
    return ""


def _values_match(want, got) -> bool:
    """Exact check of the re-read range; trailing empty cells may be trimmed
    by the Sheets API, numbers come back as formatted strings."""
    def norm(v):
        s = str(v).strip()
        try:
            return ("num", float(s.replace(",", ".")))
        except ValueError:
            return ("str", s)
    if len(got) > len(want):
        return False
    for i, row in enumerate(want):
        got_row = got[i] if i < len(got) else []
        if len(got_row) > len(row):
            return False
        for j, cell in enumerate(row):
            got_cell = got_row[j] if j < len(got_row) else ""
            if norm(cell) != norm(got_cell):
                return False
    return True


def _col_letters(n: int) -> str:
    letters = ""
    while n > 0:
        n, rem = divmod(n - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def _parse_edit_range(range_a1):
    """(c1, r1, c2, r2) 1-based for a validated explicit range."""
    m = _A1_RANGE_RE.match(str(range_a1).strip().upper())
    if not m:
        return None
    c1, r1 = _col_number(m.group(1)), int(m.group(2))
    c2, r2 = (_col_number(m.group(3)), int(m.group(4))) if m.group(3) else (c1, r1)
    return c1, r1, c2, r2


def _extract_range(values, c1, r1, c2, r2):
    """The edited block cut out of a whole-tab read."""
    return [list(row[c1 - 1:c2]) for row in values[r1 - 1:r2]]


def _outside_diff(before, after, c1, r1, c2, r2):
    """First row number whose cells OUTSIDE the edited range changed
    between the before/after whole-tab reads, or None. Trailing empty
    cells the API trims compare equal to missing ones."""
    def cell(values, r, c):
        if r - 1 < len(values) and c - 1 < len(values[r - 1]):
            return str(values[r - 1][c - 1]).strip()
        return ""
    rows = max(len(before), len(after))
    cols = max([len(r) for r in before + after] + [c2])
    for r in range(1, rows + 1):
        for c in range(1, cols + 1):
            if r1 <= r <= r2 and c1 <= c <= c2:
                continue
            if cell(before, r, c) != cell(after, r, c):
                return r
    return None


def edit_sheet(tab, range_a1, values, file=None):
    """Write values into a small explicit range, verify the whole tab.

    file is an allowlisted NAME (see resolve_sheet_file); no file means
    the main sheet, as before. All existing bounds stay: explicit range
    matching the values' shape, at most 200 cells, no formulas. The
    WHOLE tab is read before and after the write (A1:Z200, wider or
    taller when the range itself reaches past that): success needs the
    edited range to match cell by cell AND everything outside it to be
    unchanged, and the result shows the whole tab with row numbers, so
    a stale row outside the range is visible instead of hidden behind
    a range-only check (18 Dec 2026). A failed or mismatching re-read
    is reported honestly as unconfirmed.
    """
    error = _validate_edit(tab, range_a1, values)
    if error:
        return False, error
    name, sheet_id, error = resolve_sheet_file(file)
    if error:
        return False, error
    from core.sheet_thresholds import _credentials_info
    info = _credentials_info()
    if info is None:
        return False, "немає GOOGLE_SERVICE_ACCOUNT_JSON"
    try:
        from google.auth.transport.requests import Request
        from google.oauth2 import service_account
        creds = service_account.Credentials.from_service_account_info(
            info, scopes=["https://www.googleapis.com/auth/spreadsheets"])
        creds.refresh(Request())
        from urllib.parse import quote
        rng = quote(f"{tab}!{range_a1}", safe="")
        base = (f"https://sheets.googleapis.com/v4/spreadsheets/{sheet_id}"
                f"/values/")
        c1, r1, c2, r2 = _parse_edit_range(range_a1)
        full_a1 = f"A1:{_col_letters(max(26, c2))}{max(200, r2)}"
        full_url = base + quote(f"{tab}!{full_a1}", safe="")
        proxy = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
        with httpx.Client(timeout=20, proxy=proxy) as c:
            headers = {"Authorization": f"Bearer {creds.token}"}
            r0 = c.get(full_url, headers=headers)
            if r0.status_code != 200:
                return False, (f"не пишу: ціла вкладка {tab} у файлі «{name}» "
                               f"не прочиталася перед записом "
                               f"(Sheets API {r0.status_code}). "
                               "Скажи Руслані чесно.")
            before = r0.json().get("values", [])
            r = c.put(base + rng + "?valueInputOption=USER_ENTERED",
                      headers=headers,
                      json={"values": values})
            if r.status_code != 200:
                return False, f"Sheets API {r.status_code}: {r.text[:200]}"
            r_after = c.get(full_url, headers=headers)
        if r_after.status_code != 200:
            return False, (f"запис у файл «{name}», {tab}!{range_a1} НЕ підтвердився: "
                           f"перечитання цілої вкладки дало Sheets API "
                           f"{r_after.status_code}. "
                           "Скажи Руслані чесно.")
        after = r_after.json().get("values", [])
        if not _values_match(values, _extract_range(after, c1, r1, c2, r2)):
            return False, (f"запис у файл «{name}», {tab}!{range_a1} НЕ підтвердився: "
                           "у перечитаній цілій вкладці значення діапазону "
                           "не збігаються з надісланими. "
                           "Скажи Руслані чесно.")
        diff_row = _outside_diff(before, after, c1, r1, c2, r2)
        if diff_row is not None:
            return False, (f"запис у файл «{name}», {tab}!{range_a1} НЕ підтвердився "
                           f"чисто: поза діапазоном змінився рядок {diff_row} "
                           "цілої вкладки. Скажи Руслані чесно.")
        last = max([i for i, row in enumerate(after, start=1)
                    if any(str(x).strip() for x in row)] + [0])
        shown = _numbered_rows(after[:80])
        if len(after) > 80:
            shown += (f"\n... ще {len(after) - 80} рядків, "
                      "читай read_screening_sheet")
        return True, (f"записано {len(values)} рядків у файл «{name}», "
                      f"{tab}!{range_a1}, перечитано ЦІЛУ вкладку "
                      f"({tab}!{full_a1}), звірено по клітинках, поза "
                      f"діапазоном без змін, останній непорожній рядок "
                      f"{last}.\nЦіла вкладка після запису:\n{shown}")
    except Exception as e:
        logger.warning("sheet edit failed: %s", e)
        return False, str(e)[:200]
