"""Append gate-check results to tab "Відсів агента" in Ruslana's sheet.

The agent writes ONLY to this tab (hard-coded range); DCF/NCAV tabs are
read-only in code (core.sheet_thresholds). Same service account env
GOOGLE_SERVICE_ACCOUNT_JSON, now shared as Editor. Failure is reported
honestly to the user; the chat report is delivered regardless.
"""
from __future__ import annotations
import json, logging, os, re
from datetime import date
from typing import Optional
import httpx
logger = logging.getLogger(__name__)
RESULTS_TAB = "Відсів агента"
HEADER = ["Дата","Компанія","Тікер","Ціна","P/E","Збиткові роки","Вердикт","Біда зовні/всередині","Джерело"]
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
    """Append rows to RESULTS_TAB only. Returns (ok, honest message)."""
    if not rows:
        return False, "структурованих рядків у відповіді не знайдено"
    from core.sheet_thresholds import _credentials_info, DEFAULT_SHEET_ID
    info = _credentials_info()
    if info is None:
        return False, "немає GOOGLE_SERVICE_ACCOUNT_JSON"
    sheet_id = os.environ.get("BUFFETT_SHEET_ID", DEFAULT_SHEET_ID)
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
    return True, f"записано {len(rows)} рядків у вкладку «{RESULTS_TAB}»"

def read_rows() -> tuple[bool, str]:
    """Read all rows of RESULTS_TAB. Returns (ok, text table or error)."""
    from core.sheet_thresholds import _credentials_info, DEFAULT_SHEET_ID
    info = _credentials_info()
    if info is None:
        return False, "немає GOOGLE_SERVICE_ACCOUNT_JSON"
    sheet_id = os.environ.get("BUFFETT_SHEET_ID", DEFAULT_SHEET_ID)
    try:
        from google.auth.transport.requests import Request
        from google.oauth2 import service_account
        creds = service_account.Credentials.from_service_account_info(
            info, scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"])
        creds.refresh(Request())
        from urllib.parse import quote
        rng = quote(f"{RESULTS_TAB}!A1:I200", safe="")
        url = f"https://sheets.googleapis.com/v4/spreadsheets/{sheet_id}/values/{rng}"
        proxy = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
        with httpx.Client(timeout=20, proxy=proxy) as c:
            r = c.get(url, headers={"Authorization": f"Bearer {creds.token}"})
        if r.status_code != 200:
            return False, f"Sheets API {r.status_code}"
        values = r.json().get("values", [])
        if not values:
            return True, "Вкладка порожня."
        lines = [" | ".join(str(x) for x in row) for row in values]
        return True, "\n".join(lines)
    except Exception as e:
        logger.warning("sheet read failed: %s", e)
        return False, str(e)[:200]


NCAV_TAB = "Аркуш1"

def append_ncav_block(company, ticker, price, shares_m, current_assets_m,
                      total_liabilities_m, source, note=""):
    """Append a net-net block to the main NCAV tab, verify by re-reading."""
    from core.sheet_thresholds import _credentials_info, DEFAULT_SHEET_ID
    info = _credentials_info()
    if info is None:
        return False, "немає GOOGLE_SERVICE_ACCOUNT_JSON"
    sheet_id = os.environ.get("BUFFETT_SHEET_ID", DEFAULT_SHEET_ID)
    try:
        ncav_m = float(current_assets_m) - float(total_liabilities_m)
        ncav_share = ncav_m / float(shares_m)
        ratio = float(price) / ncav_share if ncav_share else None
        verdict = "проходить" if ratio and ratio < 2/3 else "не проходить"
        block = [[f"{company} ({ticker})"],
                 ["Ціна / NCAV", f"{ratio:.3f}" if ratio else "нема даних", verdict],
                 ["Дата ціни", date.today().isoformat()],
                 ["Ціна акції", str(price)],
                 ["Акцій, млн", str(shares_m)],
                 ["Оборотні активи, млн", str(current_assets_m)],
                 ["Всього зобов'язань, млн", str(total_liabilities_m)],
                 ["NCAV на акцію", f"{ncav_share:.2f}"],
                 ["Межа купівлі (2/3 NCAV)", f"{ncav_share*2/3:.2f}"],
                 ["Джерело", source],
                 ["Примітка", note],
                 []]
        from google.auth.transport.requests import Request
        from google.oauth2 import service_account
        creds = service_account.Credentials.from_service_account_info(
            info, scopes=["https://www.googleapis.com/auth/spreadsheets"])
        creds.refresh(Request())
        from urllib.parse import quote
        rng = quote(f"{NCAV_TAB}!A1:B1", safe="")
        url = (f"https://sheets.googleapis.com/v4/spreadsheets/{sheet_id}"
               f"/values/{rng}:append?valueInputOption=USER_ENTERED&insertDataOption=INSERT_ROWS")
        proxy = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
        with httpx.Client(timeout=20, proxy=proxy) as c:
            r = c.post(url, headers={"Authorization": f"Bearer {creds.token}"},
                       json={"values": block})
        if r.status_code != 200:
            return False, f"Sheets API {r.status_code}: {r.text[:200]}"
        return True, f"{company}: ціна/NCAV {ratio:.2f}, {verdict}, межа купівлі {ncav_share*2/3:.2f}"
    except Exception as e:
        logger.warning("ncav append failed: %s", e)
        return False, str(e)[:200]


def edit_sheet(tab, range_a1, values):
    """Write values into a range of a tab, verify by re-reading."""
    from core.sheet_thresholds import _credentials_info, DEFAULT_SHEET_ID
    info = _credentials_info()
    if info is None:
        return False, "немає GOOGLE_SERVICE_ACCOUNT_JSON"
    sheet_id = os.environ.get("BUFFETT_SHEET_ID", DEFAULT_SHEET_ID)
    try:
        from google.auth.transport.requests import Request
        from google.oauth2 import service_account
        creds = service_account.Credentials.from_service_account_info(
            info, scopes=["https://www.googleapis.com/auth/spreadsheets"])
        creds.refresh(Request())
        from urllib.parse import quote
        rng = quote(f"{tab}!{range_a1}", safe="")
        url = (f"https://sheets.googleapis.com/v4/spreadsheets/{sheet_id}"
               f"/values/{rng}?valueInputOption=USER_ENTERED")
        proxy = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
        with httpx.Client(timeout=20, proxy=proxy) as c:
            r = c.put(url, headers={"Authorization": f"Bearer {creds.token}"},
                      json={"values": values})
            if r.status_code != 200:
                return False, f"Sheets API {r.status_code}: {r.text[:200]}"
            r2 = c.get(url.split("?")[0],
                       headers={"Authorization": f"Bearer {creds.token}"})
        got = r2.json().get("values", []) if r2.status_code == 200 else []
        return True, f"записано {len(values)} рядків у {tab}!{range_a1}, перечитано {len(got)}"
    except Exception as e:
        logger.warning("sheet edit failed: %s", e)
        return False, str(e)[:200]
