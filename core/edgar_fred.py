"""Primary-source data tools: SEC EDGAR API (no key) + FRED API (free key).

Why (27 Dec 2026, Ruslana's word): figures for gates/DCF/panel come only
from primary sources, with a link beside every key figure. EDGAR gives
the filings themselves (10-K/10-Q/8-K/Form 4 insider/13F) with accession
numbers; FRED gives official macro series (rates, spreads, unemployment)
for the cyclical basket and entry timing. Neither tool gives a buy
verdict; they return facts with source links, missing stays missing.

EDGAR needs no registration or key, only a declared User-Agent and fair
use (SEC limit 10 requests/second; we make a handful per call).
FRED needs a free API key that Ruslana creates herself and puts into the
Render environment as FRED_API_KEY -- never into chat. Without the key
the FRED tools say so plainly and return no numbers.
"""
from __future__ import annotations

import logging
import os
import re
import xml.etree.ElementTree as ET
from datetime import date, timedelta

import requests

logger = logging.getLogger(__name__)

SEC_HEADERS = {"User-Agent": os.getenv(
    "SEC_USER_AGENT", "personal-research-agent contact@example.com")}
TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik}.json"
EFTS_URL = "https://efts.sec.gov/LATEST/search-index"
ARCHIVES = "https://www.sec.gov/Archives/edgar/data/{cik}/{acc}/{doc}"
EDGAR_READ_MAX_BYTES = 8_000_000

FRED_BASE = "https://api.stlouisfed.org/fred"
# Curated macro basket for cycle phase / entry timing. Alias -> series id.
FRED_ALIASES = {
    "10y": "DGS10",            # 10-year Treasury yield, %
    "2y": "DGS2",              # 2-year Treasury yield, %
    "curve": "T10Y2Y",         # 10y minus 2y spread, pp
    "hy_spread": "BAMLH0A0HYM2",  # high-yield credit spread, pp
    "unemployment": "UNRATE",  # unemployment rate, %
    "cpi": "CPIAUCSL",         # consumer price index, level
    "fed_funds": "FEDFUNDS",   # effective federal funds rate, %
    "vix": "VIXCLS",           # VIX volatility index
    "nfci": "NFCI",            # Chicago Fed financial conditions index
    "jobless_claims": "ICSA",  # initial jobless claims, persons/week
}
_SERIES_RE = re.compile(r"^[A-Za-z0-9_.\-]{2,40}$")

_ticker_cache: dict | None = None


def _get_json(url, params=None, headers=None):
    r = requests.get(url, headers=headers or SEC_HEADERS,
                     params=params, timeout=30)
    r.raise_for_status()
    return r.json()


# ---------------------------------------------------------------- EDGAR

def resolve_cik(symbol: str):
    """Ticker -> (cik10, company title) or (None, None). Never guesses."""
    global _ticker_cache
    sym = (symbol or "").strip().upper()
    if not sym:
        return None, None
    if _ticker_cache is None:
        data = _get_json(TICKERS_URL)
        _ticker_cache = {}
        for v in data.values():
            t = str(v.get("ticker", "")).upper()
            _ticker_cache[t] = (str(v["cik_str"]).zfill(10),
                                v.get("title", ""))
            _ticker_cache.setdefault(t.replace("-", "."),
                                     _ticker_cache[t])
    return _ticker_cache.get(sym) or _ticker_cache.get(
        sym.replace(".", "-")) or (None, None)


def _recent_filings(cik10: str) -> list[dict]:
    data = _get_json(SUBMISSIONS_URL.format(cik=cik10))
    recent = (data.get("filings") or {}).get("recent") or {}
    keys = ("accessionNumber", "filingDate", "reportDate", "form",
            "primaryDocument", "items", "primaryDocDescription")
    rows = []
    for i in range(len(recent.get("form") or [])):
        row = {k: (recent.get(k) or [None] * (i + 1))[i] for k in keys}
        acc = (row["accessionNumber"] or "").replace("-", "")
        doc = row["primaryDocument"] or ""
        row["url"] = (ARCHIVES.format(cik=int(cik10), acc=acc, doc=doc)
                      if acc and doc else "")
        rows.append(row)
    return rows


def edgar_filings(symbol: str, forms: str = "", limit: int = 10) -> str:
    """Recent EDGAR filings for a US ticker, primary-source links."""
    sym = (symbol or "").strip().upper()
    try:
        cik, title = resolve_cik(sym)
    except Exception as e:
        return f"EDGAR недоступний зараз: {e}. Цифр не вигадую."
    if not cik:
        return (f"SEC EDGAR не знайшов тікер {sym}. Перевір написання; "
                "для неамериканських компаній цей інструмент не працює.")
    wanted = {f.strip().upper() for f in (forms or "").split(",")
              if f.strip()}
    limit = max(1, min(int(limit or 10), 30))
    try:
        rows = _recent_filings(cik)
    except Exception as e:
        return f"EDGAR недоступний зараз: {e}. Цифр не вигадую."
    picked = [r for r in rows
              if not wanted or (r["form"] or "").upper() in wanted][:limit]
    head = (f"{title} ({sym}), CIK {cik}. Останні подання SEC EDGAR"
            + (f", форми {', '.join(sorted(wanted))}" if wanted else "")
            + ":")
    if not picked:
        return head + "\nТаких форм серед останніх подань нема."
    lines = [head]
    for r in picked:
        extra = ""
        if r.get("reportDate"):
            extra += f", період до {r['reportDate']}"
        if r.get("items"):
            extra += f", пункти 8-K: {r['items']}"
        lines.append(f"- {r['filingDate']} форма {r['form']}{extra}; "
                     f"accession {r['accessionNumber']}; {r['url']}")
    lines.append("Джерело первинне: SEC EDGAR submissions API. "
                 "Це список подань, не вердикт.")
    return "\n".join(lines)


def _parse_form4(xml_text: str) -> list[dict]:
    """Non-derivative transactions from a Form 4 ownership XML."""
    out = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return out
    owner = root.findtext(".//reportingOwnerId/rptOwnerName") or ""
    for tx in root.iter("nonDerivativeTransaction"):
        code = tx.findtext(".//transactionCode") or ""
        shares = tx.findtext(
            ".//transactionShares/value") or ""
        price = tx.findtext(
            ".//transactionPricePerShare/value") or ""
        when = tx.findtext(".//transactionDate/value") or ""
        acquired = tx.findtext(
            ".//transactionAcquiredDisposedCode/value") or ""
        if code or shares:
            out.append({"owner": owner.strip(), "date": when,
                        "code": code, "shares": shares,
                        "price": price, "acquired_disposed": acquired})
    return out


_CODE_WORDS = {"P": "купівля на відкритому ринку",
               "S": "продаж на відкритому ринку",
               "A": "надання/грант", "M": "виконання опціону",
               "G": "дарування", "F": "утримання податку акціями"}


def edgar_insider(symbol: str, limit: int = 10) -> str:
    """Latest Form 4 insider transactions from EDGAR, parsed, with links.

    Only code P (open-market purchase) is a buying signal; grants,
    option exercises and tax withholding are named as what they are.
    """
    sym = (symbol or "").strip().upper()
    try:
        cik, title = resolve_cik(sym)
        if not cik:
            return f"SEC EDGAR не знайшов тікер {sym}."
        rows = [r for r in _recent_filings(cik)
                if (r["form"] or "").upper() in ("4", "4/A")]
    except Exception as e:
        return f"EDGAR недоступний зараз: {e}. Цифр не вигадую."
    limit = max(1, min(int(limit or 10), 15))
    if not rows:
        return (f"{title} ({sym}): Form 4 серед останніх подань EDGAR "
                "нема. Це не доказ, що інсайдери не торгують взагалі.")
    lines = [f"{title} ({sym}), інсайдери Form 4, SEC EDGAR:"]
    for r in rows[:limit]:
        # primaryDocument often points at the XSL-rendered view; the raw
        # ownership XML sits beside it without the xsl folder prefix.
        doc = r["primaryDocument"] or ""
        raw = doc.split("/", 1)[1] if "/" in doc else doc
        url = ARCHIVES.format(
            cik=int(cik),
            acc=(r["accessionNumber"] or "").replace("-", ""), doc=raw)
        txs = []
        try:
            resp = requests.get(url, headers=SEC_HEADERS, timeout=30)
            if resp.status_code == 200:
                txs = _parse_form4(resp.text)
        except Exception:
            logger.exception("form4 fetch failed %s", url)
        if not txs:
            lines.append(f"- подано {r['filingDate']}, транзакції не "
                         f"розпарсились, перевір вручну: {r['url']}")
            continue
        for t in txs:
            word = _CODE_WORDS.get(t["code"], f"код {t['code']}")
            amount = ""
            try:
                total = float(t["shares"]) * float(t["price"])
                amount = f", сума = {t['shares']} × {t['price']} = ${total:,.0f}"
            except (TypeError, ValueError):
                pass
            lines.append(
                f"- {t['date']} {t['owner']}: {word}, "
                f"{t['shares']} акцій по ${t['price']}{amount}; "
                f"подано {r['filingDate']}; {r['url']}")
    lines.append("Сигнал лише купівля на відкритому ринку (код P), "
                 "особливо кластер кількох інсайдерів. Гранти й опціони "
                 "сигналом не є. Вердикту купувати тут нема.")
    return "\n".join(lines)


def edgar_search(query: str, forms: str = "", days: int = 30,
                 limit: int = 10) -> str:
    """EDGAR full-text search over recent filings, primary-source links."""
    q = (query or "").strip()
    if len(q) < 3:
        return "Запит для EDGAR занадто короткий, нічого не шукав."
    days = max(1, min(int(days or 30), 365))
    end = date.today()
    start = end - timedelta(days=days)
    params = {"q": q if q.startswith('"') else f'"{q}"',
              "dateRange": "custom", "startdt": start.isoformat(),
              "enddt": end.isoformat()}
    if forms.strip():
        params["forms"] = forms.strip().upper()
    try:
        payload = _get_json(EFTS_URL, params=params)
    except Exception as e:
        return f"EDGAR недоступний зараз: {e}. Цифр не вигадую."
    hits = (payload.get("hits") or {}).get("hits") or []
    total = ((payload.get("hits") or {}).get("total") or {}).get("value")
    lines = [f"SEC EDGAR full-text, запит {params['q']}, "
             f"{start} — {end}"
             + (f", форми {params['forms']}" if "forms" in params else "")
             + f": знайдено {total if total is not None else len(hits)}."]
    for hit in hits[:max(1, min(int(limit or 10), 25))]:
        src = hit.get("_source") or {}
        names = src.get("display_names") or [""]
        ciks = src.get("ciks") or [""]
        doc = str(hit.get("_id", "")).split(":", 1)
        acc = src.get("adsh") or (doc[0] if doc else "")
        fname = doc[1] if len(doc) > 1 else ""
        url = (ARCHIVES.format(cik=int(ciks[0]),
                               acc=acc.replace("-", ""), doc=fname)
               if ciks[0] and acc and fname else "")
        lines.append(f"- {src.get('file_date','')} форма "
                     f"{src.get('form','')} {names[0]}; {url}")
    if len(hits) == 0:
        lines.append("Збігів нема. Це не доказ відсутності події: "
                     "спробуй іншу точну фразу або ширший період.")
    lines.append("Кандидати неперевірені: читай саме подання за посиланням, "
                 "не заголовок. Вердикту купувати тут нема.")
    return "\n".join(lines)


# ----------------------------------------------------------------- FRED

def _fred_key() -> str:
    return os.getenv("FRED_API_KEY", "").strip()


_NO_KEY = ("FRED ключ не налаштований: цифр не вигадую. Руслана створює "
           "безкоштовний ключ на fredaccount.stlouisfed.org і кладе його "
           "в Render environment як FRED_API_KEY (не в чат). Після цього "
           "цей інструмент запрацює без зміни коду.")


def _fred_observations(series_id: str, limit: int):
    payload = _get_json(
        f"{FRED_BASE}/series/observations",
        params={"series_id": series_id, "api_key": _fred_key(),
                "file_type": "json", "sort_order": "desc",
                "limit": max(2, min(int(limit or 5), 60))},
        headers={"User-Agent": "personal-research-agent"})
    obs = []
    for o in payload.get("observations") or []:
        if o.get("value") in (None, "", "."):
            continue  # FRED marks missing as "."; never read as zero
        try:
            obs.append((o["date"], float(o["value"])))
        except (TypeError, ValueError):
            continue
    return obs


def _fred_meta(series_id: str) -> dict:
    try:
        payload = _get_json(
            f"{FRED_BASE}/series",
            params={"series_id": series_id, "api_key": _fred_key(),
                    "file_type": "json"},
            headers={"User-Agent": "personal-research-agent"})
        rows = payload.get("seriess") or []
        return rows[0] if rows else {}
    except Exception:
        return {}


def fred_series(series: str, limit: int = 5) -> str:
    """One FRED macro series: latest value, previous, change, source."""
    raw = (series or "").strip()
    series_id = FRED_ALIASES.get(raw.lower(), raw.upper())
    if not _SERIES_RE.match(series_id):
        return f"Невірний код ряду FRED: {raw!r}. Нічого не запитував."
    if not _fred_key():
        return _NO_KEY
    try:
        obs = _fred_observations(series_id, limit)
    except Exception as e:
        return f"FRED недоступний зараз: {e}. Цифр не вигадую."
    if not obs:
        return (f"FRED ряд {series_id}: спостережень нема. "
                "Перевір код ряду.")
    meta = _fred_meta(series_id)
    title = meta.get("title") or series_id
    units = meta.get("units_short") or meta.get("units") or ""
    freq = meta.get("frequency") or ""
    latest_date, latest = obs[0]
    lines = [f"FRED {series_id} — {title}"
             + (f" ({freq}, {units})" if freq or units else "") + ":"]
    if len(obs) > 1:
        prev_date, prev = obs[1]
        lines.append(f"Останнє: {latest:g} на {latest_date}; попереднє "
                     f"{prev:g} на {prev_date}; зміна = {latest:g} − "
                     f"{prev:g} = {latest - prev:+g}.")
    else:
        lines.append(f"Останнє: {latest:g} на {latest_date}.")
    lines.append("Ряд: " + "; ".join(f"{d}: {v:g}" for d, v in obs))
    lines.append(f"Джерело первинне: FRED, Federal Reserve Bank of "
                 f"St. Louis, https://fred.stlouisfed.org/series/"
                 f"{series_id}")
    return "\n".join(lines)


def fred_snapshot() -> str:
    """Curated macro basket in one call: rates, curve, spreads, jobs."""
    if not _fred_key():
        return _NO_KEY
    lines = ["FRED макрознімок (первинне джерело, Federal Reserve Bank "
             "of St. Louis):"]
    for alias, series_id in FRED_ALIASES.items():
        try:
            obs = _fred_observations(series_id, 2)
        except Exception as e:
            lines.append(f"- {alias} ({series_id}): недоступно ({e})")
            continue
        if not obs:
            lines.append(f"- {alias} ({series_id}): нема даних")
            continue
        d, v = obs[0]
        change = (f", зміна {v - obs[1][1]:+g} від {obs[1][0]}"
                  if len(obs) > 1 else "")
        lines.append(f"- {alias} ({series_id}): {v:g} на {d}{change}; "
                     f"https://fred.stlouisfed.org/series/{series_id}")
    lines.append("Це термометр циклу й умов входу, не вибір компанії "
                 "і не вердикт.")
    return "\n".join(lines)


def edgar_read(url: str, phrase: str = "", context_chars: int = 1200) -> str:
    """Read one SEC filing document; with phrase, return context windows.

    Only sec.gov Archives URLs (links from edgar_filings/edgar_search).
    Segment revenue / market disclosures live in filing text, which the
    list-only tools could not reach (30 Dec 2026)."""
    from urllib.parse import urlparse
    from core.research_fetch import html_to_text
    parsed = urlparse((url or "").strip())
    try:
        port = parsed.port
    except ValueError:
        port = -1  # invalid port: refused below, never a crash
    # Scheme/port pairing, same rule as fetch_url: http only on 80,
    # https only on 443 (or the implicit default).
    scheme_port_ok = port in (None, {"http": 80, "https": 443}.get(
        parsed.scheme))
    if parsed.scheme not in ("http", "https") or not scheme_port_ok or \
            parsed.hostname not in ("www.sec.gov", "sec.gov") or \
            not parsed.path.startswith("/Archives/"):
        logger.warning("edgar_read refused non-SEC-Archives URL "
                       "scheme=%s host=%s port=%s",
                       parsed.scheme, parsed.hostname, port)
        return ("edgar_read: тільки посилання sec.gov/Archives з "
                "edgar_filings або edgar_search.")
    # Stream with a hard cap: never load a huge filing into memory
    # before checking its size (Content-Length first when present).
    try:
        # Redirects are refused, never followed: the guarantee is
        # "only SEC Archives", and a redirect destination would not
        # be revalidated. Archives links normally resolve directly;
        # same allow_redirects=False pattern as fetch_url.
        r = requests.get(url.strip(), headers=SEC_HEADERS, timeout=30,
                         stream=True, allow_redirects=False)
        if r.status_code in (301, 302, 303, 307, 308):
            logger.warning("edgar_read redirect refused HTTP %s "
                           "path=%s location_host=%s", r.status_code,
                           parsed.path,
                           urlparse(r.headers.get("Location", "")).hostname)
            r.close()
            return ("edgar_read: SEC відповів редіректом "
                    f"(HTTP {r.status_code}), за ним не йду. "
                    "Дай пряме посилання sec.gov/Archives.")
        r.raise_for_status()
    except Exception as e:
        logger.warning("edgar_read fetch failed path=%s: %s: %s",
                       parsed.path, type(e).__name__, e)
        return f"EDGAR недоступний зараз: {e}. Цифр не вигадую."
    try:
        declared = r.headers.get("Content-Length")
        try:
            declared = int(declared) if declared is not None else None
        except (TypeError, ValueError):
            declared = None
        if declared is not None and declared > EDGAR_READ_MAX_BYTES:
            logger.warning("edgar_read over cap by Content-Length %d "
                           "path=%s", declared, parsed.path)
            return "edgar_read: документ більший за 8 МБ, не читаю цілком."
        chunks, total = [], 0
        for chunk in r.iter_content(65536):
            if not chunk:
                continue
            total += len(chunk)
            if total > EDGAR_READ_MAX_BYTES:
                logger.warning("edgar_read over cap while streaming "
                               "path=%s", parsed.path)
                return ("edgar_read: документ більший за 8 МБ, "
                        "не читаю цілком.")
            chunks.append(chunk)
        raw = b"".join(chunks).decode(r.encoding or "utf-8", "replace")
    except Exception as e:
        logger.warning("edgar_read stream failed path=%s: %s: %s",
                       parsed.path, type(e).__name__, e)
        return f"EDGAR недоступний зараз: {e}. Цифр не вигадую."
    finally:
        r.close()
    logger.info("edgar_read ok path=%s bytes=%d phrase=%s",
                parsed.path, total, bool((phrase or "").strip()))
    text = html_to_text(raw)
    head = f"Source: {url.strip()}\n"
    phrase = (phrase or "").strip()
    if not phrase:
        return head + text[:12000] + ("\n[обрізано до 12000 символів; "
                "дай phrase для точних місць]" if len(text) > 12000 else "")
    try:
        ctx = int(context_chars)
    except (TypeError, ValueError):
        ctx = 1200
    ctx = max(200, min(ctx or 1200, 4000))
    low, needle, windows, start = text.lower(), phrase.lower(), [], 0
    while len(windows) < 5:
        i = low.find(needle, start)
        if i < 0:
            break
        windows.append(text[max(0, i - ctx // 2): i + len(phrase) + ctx // 2])
        start = i + len(phrase)
    if not windows:
        return head + f"Фрази «{phrase}» у документі нема."
    return head + f"Збігів показано: {len(windows)}.\n\n---\n\n".join([""] + windows)
