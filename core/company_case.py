"""Record a full company case block on the DCF tab of the main sheet.

Template agreed 20 Dec 2026 after the Adobe test: the agent could do
the analysis but had no tool to fill the case into Excel. One block,
columns A:C (label | value | formula in words and numbers), labels
matching core.sheet_thresholds.parse_dcf_rows so the price watch picks
the buy limit up from the sheet. FCF and the buy limit are LIVE
formulas (=OCF-capex, =value*0.7; DCF margin is 30%, Graham 2/3 is
net-net only), with the same formula written in words beside them.
Missing data stays an empty cell, never invented. An existing block
for the ticker is never overwritten. Success only after a re-read
shows the block with the formula results matching.
"""
from __future__ import annotations
import logging, os, re
import httpx
logger = logging.getLogger(__name__)
CASE_TAB = "Оцінка — DCF"
_MAX_TEXT = 1000


def _num(value, name):
    """(float|None, error). None/'' means missing -> empty cell."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None, ""
    try:
        return float(str(value).replace(",", ".").replace(" ", "")), ""
    except ValueError:
        return None, f"{name} має бути числом, а не {value!r}"


def _text(value):
    return str(value or "").strip()[:_MAX_TEXT]


def build_case_block(case: dict, start_row: int):
    """(block rows A:C, error). start_row is 1-based sheet row of the
    title, needed so live formulas point at the right cells."""
    company = _text(case.get("company"))
    ticker = _text(case.get("ticker")).upper()
    price_date = _text(case.get("price_date"))
    sources = _text(case.get("sources"))
    if not company or not ticker:
        return None, "нема компанії або тікера"
    if not price_date:
        return None, "нема дати ціни (price_date, YYYY-MM-DD)"
    if not sources:
        return None, "нема джерел цифр"
    nums = {}
    for key, label in (("price", "ціна"), ("wonderful_score", "бал чудової"),
                       ("current_assets_m", "оборотні активи"),
                       ("total_liabilities_m", "зобов'язання"),
                       ("shares_m", "акції"), ("revenue_m", "виручка"),
                       ("ocf_m", "OCF"), ("capex_m", "capex"),
                       ("dcf_value", "цінність DCF"),
                       ("growth_pct", "зростання"), ("discount_pct", "дисконт"),
                       ("terminal_pct", "термінальне зростання")):
        nums[key], err = _num(case.get(key), label)
        if err:
            return None, err
    if nums["price"] is not None and nums["price"] <= 0:
        return None, "ціна має бути додатною"
    if nums["dcf_value"] is not None and nums["dcf_value"] <= 0:
        return None, "цінність DCF має бути додатною"
    if nums["wonderful_score"] is not None and not 0 <= nums["wonderful_score"] <= 100:
        return None, "бал чудової компанії від 0 до 100"
    cur = _text(case.get("currency")) or "$"
    verdict = _text(case.get("verdict"))
    rows = [[f"{company} ({ticker}) — оцінка DCF: кейс агента", "", ""],
            ["Дата ціни", price_date, ""],
            [f"Ціна акції, {cur}", nums["price"] if nums["price"] is not None else "", ""],
            ["Сигнал: Купувати / Тримати / Продавати", verdict, ""]]
    score = nums["wonderful_score"]
    zone = "" if score is None else ("зелена" if score >= 80 else
                                     "жовта" if score >= 60 else "червона")
    rows.append(["Блок чудової компанії, %", score if score is not None else "", zone])
    rows.append(["Менеджмент", _text(case.get("management")), ""])
    from core.abbreviations import note_line
    for label, key, note in (
            ("Баланс: оборотні активи, млн", "current_assets_m", ""),
            ("Баланс: усі зобов'язання, млн", "total_liabilities_m", ""),
            ("Акцій в обігу, млн", "shares_m", ""),
            ("Виручка, млн", "revenue_m", ""),
            ("Операційний потік OCF, млн", "ocf_m", note_line("OCF")),
            ("Capex, млн", "capex_m", note_line("capex"))):
        rows.append([label, nums[key] if nums[key] is not None else "", note])
    ocf_row = start_row + 10         # OCF is rows[10], capex rows[11]
    capex_row = start_row + 11
    if nums["ocf_m"] is not None and nums["capex_m"] is not None:
        fcf = nums["ocf_m"] - nums["capex_m"]
        rows.append(["Вільний потік FCF, млн", f"=B{ocf_row}-B{capex_row}",
                     f"FCF = OCF − capex = {nums['ocf_m']:g} − {nums['capex_m']:g} = {fcf:g}. " + note_line("FCF")])
    else:
        rows.append(["Вільний потік FCF, млн", "",
                     "FCF = OCF − capex; нема OCF або capex, не рахую. " + note_line("FCF")])
    for label, key in (("DCF: зростання FCF, % на рік", "growth_pct"),
                       ("DCF: ставка дисконту, %", "discount_pct"),
                       ("DCF: термінальне зростання, %", "terminal_pct")):
        rows.append([label, nums[key] if nums[key] is not None else "",
                     note_line("DCF")])
    rows.append(["DCF припущення", _text(case.get("dcf_assumptions")), ""])
    value = nums["dcf_value"]
    rows.append([f"Цінність DCF на акцію, {cur}", value if value is not None else "", note_line("DCF")])
    value_row = start_row + len(rows) - 1
    if value is not None:
        rows.append(["Ціна купівлі (запас 30% від вартості)", f"=B{value_row}*0.7",
                     f"Межа купівлі = цінність × 0,7 = {value:g} × 0,7 = {value * 0.7:.2f}"])
    else:
        rows.append(["Ціна купівлі (запас 30% від вартості)", "",
                     "Межа купівлі = цінність × 0,7; нема цінності, не рахую"])
    rows.append(["Вердикт", _text(case.get("conclusion")) or verdict, ""])
    rows.append(["Джерела", sources, ""])
    from core.abbreviations import found_in
    block_text = " ".join(str(c) for r in rows for c in r)
    for abbr in found_in(block_text):
        rows.append([f"Нотатка: {abbr}", "", note_line(abbr)])
    rows.append(["", "", ""])
    return rows, ""


def _api():
    from core.sheet_thresholds import _credentials_info, DEFAULT_SHEET_ID
    info = _credentials_info()
    if info is None:
        return None, "немає GOOGLE_SERVICE_ACCOUNT_JSON"
    from google.auth.transport.requests import Request
    from google.oauth2 import service_account
    creds = service_account.Credentials.from_service_account_info(
        info, scopes=["https://www.googleapis.com/auth/spreadsheets"])
    creds.refresh(Request())
    return (os.environ.get("BUFFETT_SHEET_ID", DEFAULT_SHEET_ID), creds.token), ""


def _read(sheet_id, token):
    from urllib.parse import quote
    rng = quote(f"{CASE_TAB}!A1:C2000", safe="")
    url = f"https://sheets.googleapis.com/v4/spreadsheets/{sheet_id}/values/{rng}"
    proxy = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
    with httpx.Client(timeout=20, proxy=proxy) as c:
        r = c.get(url, headers={"Authorization": f"Bearer {token}"})
    r.raise_for_status()
    return r.json().get("values", [])


def _gid(sheet_id, token):
    url = f"https://sheets.googleapis.com/v4/spreadsheets/{sheet_id}"
    proxy = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
    with httpx.Client(timeout=20, proxy=proxy) as c:
        r = c.get(url, headers={"Authorization": f"Bearer {token}"})
    r.raise_for_status()
    for sh in r.json().get("sheets", []):
        if sh["properties"]["title"] == CASE_TAB:
            return sh["properties"]["sheetId"]
    raise RuntimeError(f"вкладки {CASE_TAB} нема")


def _batch(sheet_id, token, requests):
    url = f"https://sheets.googleapis.com/v4/spreadsheets/{sheet_id}:batchUpdate"
    proxy = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
    with httpx.Client(timeout=20, proxy=proxy) as c:
        r = c.post(url, headers={"Authorization": f"Bearer {token}"},
                   json={"requests": requests})
    if r.status_code != 200:
        raise RuntimeError(f"Sheets API {r.status_code}: {r.text[:200]}")


def _write(sheet_id, token, start_row0, values):
    from urllib.parse import quote
    rng = quote(f"{CASE_TAB}!A{start_row0 + 1}", safe="")
    url = (f"https://sheets.googleapis.com/v4/spreadsheets/{sheet_id}"
           f"/values/{rng}?valueInputOption=USER_ENTERED")
    proxy = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
    with httpx.Client(timeout=20, proxy=proxy) as c:
        r = c.put(url, headers={"Authorization": f"Bearer {token}"},
                  json={"values": values})
    if r.status_code != 200:
        raise RuntimeError(f"Sheets API {r.status_code}: {r.text[:200]}")


def _title_ticker(row):
    m = re.match(r"^.+?\(([^)]+)\)\s*—\s*оцінка DCF", str(row[0]).strip()) if row else None
    return m.group(1).strip().upper() if m else None


def record_company_case(case: dict):
    """Append one case block at the end of the DCF tab, verify by
    re-reading. Returns (ok, honest message)."""
    api, err = _api()
    if api is None:
        return False, err
    sheet_id, token = api
    try:
        rows = _read(sheet_id, token)
        ticker = _text(case.get("ticker")).upper()
        for i, row in enumerate(rows):
            if _title_ticker(row) == ticker and ticker:
                return False, (f"{ticker} уже є у вкладці «{CASE_TAB}» "
                               f"(рядок {i + 1}), не перезаписую")
        last = max([i for i, r in enumerate(rows)
                    if any(str(x).strip() for x in r)] + [-1])
        at = last + 2 if last >= 0 else 0     # one blank row after last block
        block, err = build_case_block(case, at + 1)
        if err:
            return False, err
        gid = _gid(sheet_id, token)
        _batch(sheet_id, token, [{"insertDimension": {
            "range": {"sheetId": gid, "dimension": "ROWS",
                      "startIndex": at, "endIndex": at + len(block)},
            "inheritFromBefore": False}}])
        _write(sheet_id, token, at, block)
        after = _read(sheet_id, token)
        found = next((i for i, r in enumerate(after)
                      if _title_ticker(r) == ticker), None)
        if found is None:
            return False, (f"{ticker}: запис НЕ підтвердився перечитуванням. "
                           "Скажи Руслані чесно.")
        from core.sheet_thresholds import parse_number
        got = {str(r[0]).strip(): (r[1] if len(r) > 1 else "")
               for r in after[found:found + len(block)] if r}
        value, _ = _num(case.get("dcf_value"), "цінність")
        if value is not None:
            limit = parse_number(got.get("Ціна купівлі (запас 30% від вартості)"))
            if limit is None or abs(limit - value * 0.7) > 0.01:
                return False, (f"{ticker}: межа купівлі в перечитаному блоці "
                               f"{limit!r}, а мала бути {value * 0.7:.2f}. "
                               "Скажи Руслані чесно.")
        ocf, _ = _num(case.get("ocf_m"), "OCF")
        capex, _ = _num(case.get("capex_m"), "capex")
        if ocf is not None and capex is not None:
            fcf = parse_number(got.get("Вільний потік FCF, млн"))
            if fcf is None or abs(fcf - (ocf - capex)) > 0.01:
                return False, (f"{ticker}: FCF у перечитаному блоці {fcf!r}, "
                               f"а мав бути {ocf - capex:g}. Скажи Руслані чесно.")
        limit_txt = f", межа купівлі {value * 0.7:.2f}" if value is not None else ""
        return True, (f"кейс {case.get('company')} ({ticker}) записано у "
                      f"«{CASE_TAB}», рядок {found + 1}{limit_txt}, "
                      "перевірено перечитуванням")
    except Exception as e:
        logger.warning("company case append failed: %s", e)
        return False, str(e)[:200]
