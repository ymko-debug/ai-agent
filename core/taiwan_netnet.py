"""Taiwan net-net screener from free TWSE OpenAPI (no key).

Endpoints (latest filed quarter only, amounts in thousand TWD):
balance t187ap07_L_ci/_mim, income t187ap06_L_ci/_mim (general and
mixed industries only -- banks/insurers/securities excluded, NCAV
does not work for financials), company basics t187ap03_L (issued
ordinary shares), daily prices exchangeReport/STOCK_DAY_ALL.
Shares = issued ordinary minus treasury held. Profit gate: parent
net income year-to-date > 0; OpenAPI serves only the latest quarter,
so loss-year history is NOT verified here -- output says so.
Gate price/NCAV <= 1, verdict only «спостерігати».
"""
from __future__ import annotations
import requests

BASE = "https://openapi.twse.com.tw/v1/"
HEADERS = {"User-Agent": "personal-research-agent contact@example.com"}
BALANCE = ("opendata/t187ap07_L_ci", "opendata/t187ap07_L_mim")
INCOME = ("opendata/t187ap06_L_ci", "opendata/t187ap06_L_mim")


def _get(path):
    r = requests.get(BASE + path, headers=HEADERS, timeout=30)
    if r.status_code != 200:
        return []
    data = r.json()
    return data if isinstance(data, list) else []


def _num(v):
    try:
        return float(str(v).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def _roc_date(s):
    """ROC date 1151221 -> 2026-12-21; year/quarter -> period end."""
    s = str(s or "").strip()
    if len(s) == 7 and s.isdigit():
        return f"{int(s[:3]) + 1911}-{s[3:5]}-{s[5:]}"
    return s or None


def candidates(balance_rows, income_rows, basics_rows, price_rows):
    """Pure gate logic, fake-data testable. Amounts thousand TWD."""
    income = {r.get("公司代號"): r for r in income_rows}
    basics = {r.get("公司代號"): r for r in basics_rows}
    prices = {r.get("Code"): r for r in price_rows}
    out = []
    for b in balance_rows:
        code = b.get("公司代號")
        inc, bas, pr = income.get(code), basics.get(code), prices.get(code)
        if not code or inc is None or bas is None or pr is None:
            continue
        ca = _num(b.get("流動資產"))
        tl = _num(b.get("負債總計")) or _num(b.get("負債總額"))
        issued = _num(bas.get("已發行普通股數或TDR原股發行股數"))
        treasury = _num(b.get("母公司暨子公司所持有之母公司庫藏股股數（單位：股）")) or 0
        profit = _num(inc.get("淨利（淨損）歸屬於母公司業主"))
        price = _num(pr.get("ClosingPrice"))
        volume = _num(pr.get("TradeVolume")) or 0
        if None in (ca, tl, issued, profit, price) or price <= 0:
            continue
        shares = issued - treasury
        ncav = (ca - tl) * 1000  # thousand TWD -> TWD
        op = _num(inc.get("營業利益（損失）"))
        if shares <= 0 or ncav <= 0 or profit <= 0 or (op is not None and op <= 0):
            continue
        ncav_ps = ncav / shares
        ratio = price / ncav_ps
        if ratio > 1:
            continue
        year = _num(b.get("年度"))
        out.append({
            "code": code, "ticker": f"{code}.TW",
            "name": b.get("公司名稱") or pr.get("Name"),
            "price": price, "price_date": _roc_date(pr.get("Date")),
            "volume": volume, "current_assets": ca * 1000,
            "total_liabilities": tl * 1000, "shares": shares,
            "ncav": ncav, "ncav_per_share": ncav_ps, "ratio": ratio,
            "net_income_ytd": profit * 1000,
            "period": (f"{int(year) + 1911}Q{b.get('季別')}"
                       if year else None),
            "eps": _num(inc.get("基本每股盈餘（元）")),
            "revenue": (_num(inc.get("營業收入")) or _num(inc.get("收入"))),
        })
    return sorted(out, key=lambda x: x["ratio"])


def fetch_all():
    balance = [r for ep in BALANCE for r in _get(ep)]
    income = [r for ep in INCOME for r in _get(ep)]
    basics = _get("opendata/t187ap03_L")
    prices = _get("exchangeReport/STOCK_DAY_ALL")
    return balance, income, basics, prices


def taiwan_company(code: str) -> dict:
    """One company in financials.py dict shape, for company_financials."""
    balance, income, basics, _prices = fetch_all()
    inc = next((r for r in income if r.get("公司代號") == code), None)
    bas = next((r for r in basics if r.get("公司代號") == code), None)
    b = next((r for r in balance if r.get("公司代號") == code), None)
    if b is None or bas is None:
        return {"error": f"TWSE OpenAPI не знайшов код {code} "
                         "(тільки загальна/змішана галузь, не фінансові)."}
    issued = _num(bas.get("已發行普通股數或TDR原股發行股數"))
    treasury = _num(b.get("母公司暨子公司所持有之母公司庫藏股股數（單位：股）")) or 0
    ca, tl = _num(b.get("流動資產")), _num(b.get("負債總計")) or _num(b.get("負債總額"))
    year = _num(b.get("年度"))
    q = int(_num(b.get("季別")) or 0)
    period = None
    if year and q:
        period = f"{int(year) + 1911}-{q * 3:02d}-{'30' if q in (2, 3) else '31'}"
    profit = _num(inc.get("淨利（淨損）歸屬於母公司業主")) if inc else None
    revenue = None
    if inc:
        revenue = _num(inc.get("營業收入")) or _num(inc.get("收入"))
    return {"name": b.get("公司名稱"),
            "current_assets": ca * 1000 if ca is not None else None,
            "total_liabilities": tl * 1000 if tl is not None else None,
            "shares": (issued - treasury) if issued else None,
            "period": period,
            "net_income": profit * 1000 if profit is not None else None,
            "eps": _num(inc.get("基本每股盈餘（元）")) if inc else None,
            "revenue": revenue * 1000 if revenue is not None else None,
            "ocf": None, "capex": None, "flow_period": period,
            "filed": _roc_date(b.get("出表日期")),
            "balance_currency": "TWD", "form": None,
            "source": "TWSE OpenAPI (офіційні звіти, останній квартал, "
                      "прибуток з початку року, історія збиткових років "
                      "цим джерелом не перевіряється)"}


def screen_taiwan_netnet(limit=25) -> str:
    try:
        balance, income, basics, prices = fetch_all()
    except Exception as e:
        return f"Taiwan net-net скринер не спрацював: {e}"
    if not balance or not prices:
        return "TWSE OpenAPI не віддав балансів або цін."
    all_passed = candidates(balance, income, basics, prices)
    passed = all_passed[:limit]
    lines = [f"Taiwan net-net (TWSE OpenAPI, баланс {passed[0]['period'] if passed else '?'}, "
             f"ціни {passed[0]['price_date'] if passed else '?'}): "
             f"компаній у балансах {len(balance)}, пройшли NCAV>0, "
             f"прибуток з початку року >0, ціна/NCAV<=1: {len(all_passed)}, показано {len(passed)}."]
    for c in passed:
        lines.append(
            f"{c['name']} ({c['ticker']}): ціна {c['price']} TWD "
            f"({c['price_date']}, обсяг {c['volume']:.0f}), "
            f"NCAV/акцію = ({c['current_assets']:.0f} - "
            f"{c['total_liabilities']:.0f}) / {c['shares']:.0f} = "
            f"{c['ncav_per_share']:.2f}, ціна/NCAV = {c['price']} / "
            f"{c['ncav_per_share']:.2f} = {c['ratio']:.2f}, "
            f"прибуток з початку року {c['net_income_ytd']:.0f} TWD, "
            f"баланс {c['period']}, вердикт тільки спостерігати")
    lines.append("Увага: OpenAPI дає тільки останній квартал, історію "
                 "збиткових років не перевірено. Перед записом перевір "
                 "кожного company_financials (код.TW) і збиткові роки "
                 "окремо, вердикт тільки спостерігати, ніколи купувати "
                 "зі скринера.")
    from core.abbreviations import append_notes
    return append_notes("\n".join(lines))
