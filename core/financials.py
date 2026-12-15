"""Company balance-sheet data for NCAV/screening.

Japan (.T): EDINET DB (official EDINET filings), free key in
EDINETDB_API_KEY env, 100 requests/day.
US: SEC EDGAR XBRL companyconcept, no key.
Price: Yahoo chart API (same source as price watch).
"""
from __future__ import annotations
import os, requests
HEADERS = {"User-Agent": "Mozilla/5.0 (personal research agent)"}

def _price(symbol):
    try:
        r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}",
                         params={"interval": "1d", "range": "1d"},
                         headers=HEADERS, timeout=15)
        meta = r.json()["chart"]["result"][0]["meta"]
        return meta.get("regularMarketPrice"), meta.get("currency")
    except Exception:
        return None, None

def _japan(code4: str) -> dict:
    key = os.getenv("EDINETDB_API_KEY", "")
    if not key:
        return {"error": "Нема ключа EDINETDB_API_KEY у Render."}
    h = {**HEADERS, "X-API-Key": key}
    r = requests.get("https://edinetdb.jp/v1/search",
                     params={"q": code4}, headers=h, timeout=20)
    rows = r.json().get("data", [])
    match = next((x for x in rows if str(x.get("sec_code", "")).startswith(code4)), None)
    if not match:
        return {"error": f"EDINET DB не знайшов код {code4}."}
    r = requests.get(
        f"https://edinetdb.jp/v1/companies/{match['edinet_code']}/financials",
        params={"period": "annual"}, headers=h, timeout=20)
    data = r.json().get("data") or []
    if not data:
        return {"error": "EDINET DB не віддав фінансових даних."}
    row = data[-1]
    if row.get("shares_outstanding") is None:
        try:
            r2 = requests.get(
                f"https://edinetdb.jp/v1/companies/{match['edinet_code']}",
                headers=h, timeout=20)
            detail = r2.json().get("data", {})
            latest = detail.get("latest_financials") or detail
            for k in ("shares_outstanding_excluding_treasury",
                      "shares_outstanding"):
                if latest.get(k) is not None:
                    row["shares_outstanding"] = latest[k]
                    break
        except Exception:
            pass
    def pick(*names):
        for n in names:
            if row.get(n) is not None:
                return row[n]
    return {"name": match.get("name_en"),
            "current_assets": pick("current_assets", "total_current_assets"),
            "total_liabilities": pick("total_liabilities", "liabilities"),
            "shares": pick("shares_outstanding_excluding_treasury", "shares_outstanding", "issued_shares"),
            "period": pick("fiscal_year", "period_end", "fiscal_period_end"),
            "source": "EDINET DB (офіційні звіти EDINET)"}

def _sec(ticker: str) -> dict:
    h = {"User-Agent": "personal-research-agent contact@example.com"}
    r = requests.get("https://www.sec.gov/files/company_tickers.json",
                     headers=h, timeout=20)
    cik = next((str(v["cik_str"]).zfill(10) for v in r.json().values()
                if v["ticker"] == ticker), None)
    if not cik:
        return {"error": f"SEC не знайшов тікер {ticker}."}
    r = requests.get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json",
                     headers=h, timeout=30)
    facts = r.json().get("facts", {})
    def latest(taxonomy, tag):
        units = facts.get(taxonomy, {}).get(tag, {}).get("units", {})
        vals = [v for vs in units.values() for v in vs]
        annual = [v for v in vals if v.get("form") in ("10-K", "20-F")]
        pool = annual or vals
        return max(pool, key=lambda v: v.get("end", "")) if pool else {}
    ca = latest("us-gaap", "AssetsCurrent")
    tl = latest("us-gaap", "Liabilities")
    sh = latest("dei", "EntityCommonStockSharesOutstanding") or \
        latest("us-gaap", "WeightedAverageNumberOfSharesOutstandingBasic")
    return {"current_assets": ca.get("val"), "total_liabilities": tl.get("val"),
            "shares": sh.get("val"), "period": ca.get("end"),
            "source": "SEC EDGAR XBRL (увага: баланс може бути в іншій валюті, ніж ціна ADS)"}

def company_financials(symbol: str) -> str:
    sym = symbol.strip().upper()
    price, currency = _price(sym)
    try:
        d = _japan(sym[:-2]) if sym.endswith(".T") else _sec(sym)
    except Exception as e:
        return f"Не вдалося отримати баланс {sym}: {e}"
    if d.get("error"):
        return d["error"]
    ca, tl, sh = d["current_assets"], d["total_liabilities"], d["shares"]
    lines = [f"{d.get('name') or sym} ({sym}): ціна {price} {currency}",
             f"Баланс, період {d['period']}: оборотні активи {ca}, "
             f"усі зобов'язання {tl}, акцій {sh}",
             f"Джерело: {d['source']}; ціна Yahoo Finance"]
    if ca and tl and sh and price:
        ncav = (ca - tl) / sh
        lines.append(f"NCAV на акцію = {ncav:.2f} {currency}; ціна/NCAV = "
                     f"{price / ncav:.2f}" if ncav > 0 else "NCAV від'ємний.")
    else:
        lines.append("Чогось бракує для NCAV — цифри вище, рахуй чесно.")
    return "\n".join(lines)
