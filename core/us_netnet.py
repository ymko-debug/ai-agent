"""US net-net screener from free SEC EDGAR frames (bulk XBRL).

One frames request per concept covers every filer for a period, so
screening thousands of US companies costs ~5 requests, no key.
Concepts (latest quarter instant frame with data, annual profit):
AssetsCurrent, Liabilities, shares (dei cover tag first, then
us-gaap total — first hit wins, never summed, same rule as
core/financials.py), NetIncomeLoss for the last full year.
Prefilter in code: NCAV > 0 and profitable. Only then Yahoo prices,
capped, and the gate price/NCAV <= 1. Verdict is only ever
«спостерігати» — never a buy verdict from a screener; recording is
the agent's record_screening_result with that verdict.
Foreign ADS issuers can slip in (ordinary shares vs ADS price);
the output says verify with company_financials before recording.
"""
from __future__ import annotations
from datetime import date
import requests

HEADERS = {"User-Agent": "personal-research-agent contact@example.com"}
FRAMES = "https://data.sec.gov/api/xbrl/frames/{tax}/{tag}/{unit}/{period}.json"


def _frame(tax, tag, unit, period):
    r = requests.get(FRAMES.format(tax=tax, tag=tag, unit=unit,
                                   period=period),
                     headers=HEADERS, timeout=30)
    if r.status_code != 200:
        return []
    return r.json().get("data", [])


def _quarter_periods(today=None):
    """Latest instant-frame periods to try, newest first."""
    d = today or date.today()
    y, q = d.year, (d.month - 1) // 3 + 1
    out = []
    for _ in range(4):
        out.append(f"CY{y}Q{q}I")
        q -= 1
        if q == 0:
            y, q = y - 1, 4
    return out


def _by_cik(rows):
    return {r["cik"]: r for r in rows if r.get("cik") and r.get("val") is not None}


def candidates(ca_rows, tl_rows, sh_rows, ni_rows, tickers):
    """Pure gate logic, fake-data testable. Returns prefilter list
    sorted by NCAV descending (biggest cushion first)."""
    ca, tl, sh, ni = (_by_cik(x) for x in (ca_rows, tl_rows, sh_rows, ni_rows))
    out = []
    for cik, row in ca.items():
        if cik not in tl or cik not in sh or cik not in tickers:
            continue
        ncav = row["val"] - tl[cik]["val"]
        shares = sh[cik]["val"]
        profit = ni.get(cik, {}).get("val")
        if ncav <= 0 or not shares or profit is None or profit <= 0:
            continue
        out.append({"cik": cik, "ticker": tickers[cik]["ticker"],
                    "name": row.get("entityName") or tickers[cik]["title"],
                    "ncav": ncav, "shares": shares,
                    "ncav_per_share": ncav / shares,
                    "net_income": profit, "period_end": row.get("end")})
    return sorted(out, key=lambda x: -x["ncav"])


def screen_us_netnet(limit=25, max_price_checks=200, today=None) -> str:
    from core.financials import _price
    try:
        r = requests.get("https://www.sec.gov/files/company_tickers.json",
                         headers=HEADERS, timeout=20)
        tickers = {v["cik_str"]: v for v in r.json().values()}
        period, ca_rows = None, []
        for p in _quarter_periods(today):
            ca_rows = _frame("us-gaap", "AssetsCurrent", "USD", p)
            if len(ca_rows) > 500:  # a real quarter, not first filers
                period = p
                break
        if not period:
            return "SEC frames: нема свіжого квартального кадру балансів."
        tl_rows = _frame("us-gaap", "Liabilities", "USD", period)
        sh_rows = _frame("dei", "EntityCommonStockSharesOutstanding",
                         "shares", period)
        seen = {x["cik"] for x in sh_rows}
        sh_rows += [x for x in _frame("us-gaap",
                    "CommonStockSharesOutstanding", "shares", period)
                    if x["cik"] not in seen]
        year = (today or date.today()).year
        ni_rows = _frame("us-gaap", "NetIncomeLoss", "USD", f"CY{year-1}")
        if not ni_rows:
            ni_rows = _frame("us-gaap", "NetIncomeLoss", "USD", f"CY{year-2}")
    except Exception as e:
        return f"US net-net скринер не спрацював: {e}"
    pool = candidates(ca_rows, tl_rows, sh_rows, ni_rows, tickers)
    # Yahoo prices in parallel batches: serial 80 checks took ~60s
    # live; nightly can afford it, chat cannot.
    from concurrent.futures import ThreadPoolExecutor
    passed, checked = [], 0
    pool_total = len(pool)
    pool = pool[:max_price_checks]
    with ThreadPoolExecutor(max_workers=10) as ex:
        prices = list(ex.map(lambda c: _price(c["ticker"]), pool))
    for c, (price, ccy) in zip(pool, prices):
        checked += 1
        if not price or ccy != "USD":
            continue
        ratio = price / c["ncav_per_share"]
        if ratio <= 1:
            passed.append({**c, "price": price, "ratio": ratio})
    passed = sorted(passed, key=lambda x: x["ratio"])[:limit]
    lines = [f"US net-net (SEC frames {period}, прибуток за повний рік): "
             f"передфільтр NCAV>0 і прибуткові — {pool_total}, "
             f"цін перевірено {checked}, пройшли ціна/NCAV<=1: {len(passed)}."]
    for c in passed:
        lines.append(
            f"{c['name']} ({c['ticker']}): ціна {c['price']} USD, "
            f"NCAV/акцію = {c['ncav_per_share']:.2f}, "
            f"ціна/NCAV = {c['price']:.2f} / {c['ncav_per_share']:.2f} "
            f"= {c['ratio']:.2f}, прибуток {c['net_income']:.0f}, "
            f"баланс {c['period_end']}, вердикт тільки спостерігати")
    lines.append("Перед записом перевір кожного company_financials "
                 "(ADS/валюта/дата балансу), вердикт тільки спостерігати, "
                 "ніколи купувати зі скринера.")
    from core.abbreviations import append_notes
    return append_notes("\n".join(lines))
