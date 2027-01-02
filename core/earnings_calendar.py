"""Earnings calendar: official report dates, never estimates in disguise.

For a batch of tickers, look for the NEXT earnings/results announcement
date on primary sources only: the company's own IR page, the exchange
(TSE/JPX for .T tickers) or the regulator filing system (SEC EDGAR for
US tickers, EDINET/TDnet disclosures for Japan).  Discovery goes through
the existing web_search + fetch_url tools, so every date carries the
exact source URL it was read from.

Honesty rules, enforced in code:
- A date is "official" only when read on a primary-source page (company
  IR / exchange / regulator) in an earnings context.  Aggregator
  calendars (Zacks, MarketBeat, earningswhispers, ...) are leads, never
  evidence: their dates are reported as secondary estimates.
- When no official date is found the result says so explicitly
  («офіційної нема») and any window shown is labelled an estimate with
  its basis (filing deadline), never presented as the date.
- Results are cached 7 days per ticker (file cache; Render's disk is
  ephemeral, so a restart simply re-checks).  Batch is capped so one
  call cannot burn the whole tool-round budget: 43 companies = a few
  batched calls, not 86 search+fetch rounds.
"""
from __future__ import annotations

import json
import os
import re
import time
from datetime import date, timedelta
from urllib.parse import urlparse

CACHE_TTL_SECONDS = 7 * 24 * 3600
MAX_BATCH = 15
_CACHE_PATH = os.getenv("EARNINGS_CACHE_PATH", "/tmp/earnings_calendar_cache.json")

# Aggregator/secondary calendars: a date from these is never "official".
_SECONDARY_DOMAINS = (
    "zacks.com", "marketbeat.com", "earningswhispers.com", "benzinga.com",
    "seekingalpha.com", "stocktwits.com", "wallstreetzen.com",
    "companiesmarketcap.com", "stockanalysis.com", "fintel.io",
    "kabutan.jp", "minkabu.jp", "traders.co.jp", "nikkei.com",
    "yahoo.com", "yahoo.co.jp", "google.com", "bing.com",
)
# Primary-source host hints: exchange / regulator.
_PRIMARY_HINTS = (
    "jpx.co.jp", "tse.or.jp", "edinet-fsa.go.jp", "disclosure.edinet-fsa.go.jp",
    "sec.gov", "twse.com.tw", "mops.twse.com.tw",
)
_EARNINGS_WORDS = (
    "earnings", "results", "決算", "発表予定", "financial results",
    "quarterly", "annual report", "10-k", "10-q", "有価証券報告書",
    "investor relations", "ir情報", "irライブラリ",
)

_MONTHS = {m: i + 1 for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july",
     "august", "september", "october", "november", "december"])}
_MONTHS.update({m[:3]: n for m, n in list(_MONTHS.items())})


def _parse_dates(text: str) -> list[date]:
    """All calendar dates in text: ISO, 2027年2月5日, February 5, 2027,
    5 February 2027, 02/05/2027 (US).  Invalid dates are dropped."""
    found: list[date] = []

    def add(y, m, d):
        try:
            found.append(date(int(y), int(m), int(d)))
        except (ValueError, TypeError):
            pass

    for y, m, d in re.findall(r"(20\d{2})[-/](\d{1,2})[-/](\d{1,2})", text):
        add(y, m, d)
    for y, m, d in re.findall(r"(20\d{2})年\s*(\d{1,2})月\s*(\d{1,2})日", text):
        add(y, m, d)
    for mon, d, y in re.findall(
            r"([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(20\d{2})", text):
        if mon.lower() in _MONTHS:
            add(y, _MONTHS[mon.lower()], d)
    for d, mon, y in re.findall(
            r"(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]{3,9})\.?\s+(20\d{2})", text):
        if mon.lower() in _MONTHS:
            add(y, _MONTHS[mon.lower()], d)
    for m, d, y in re.findall(r"\b(\d{1,2})/(\d{1,2})/(20\d{2})\b", text):
        add(y, m, d)
    return found


def _host(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").lower()
    except ValueError:
        return ""


def _is_secondary(url: str) -> bool:
    host = _host(url)
    return any(host == d or host.endswith("." + d) for d in _SECONDARY_DOMAINS)


def _is_primary(url: str) -> bool:
    host = _host(url)
    if any(host == d or host.endswith("." + d) for d in _PRIMARY_HINTS):
        return True
    # Company IR pages live on the company's own domain: an /ir/ or
    # /investor path on a non-aggregator host counts as primary.
    path = urlparse(url).path.lower()
    return (not _is_secondary(url)) and bool(
        re.search(r"/(ir|investors?|investor-relations)(/|$)", path))


def _extract_official_date(text: str, today: date) -> date | None:
    """Nearest future date that sits in an earnings context window."""
    low = text.lower()
    best: date | None = None
    for m in re.finditer(r"20\d{2}|january|february|march|april|may|june|"
                         r"july|august|september|october|november|december", low):
        window = text[max(0, m.start() - 220): m.start() + 220]
        if not any(w in window.lower() for w in _EARNINGS_WORDS):
            continue
        for d in _parse_dates(window):
            if today <= d <= today + timedelta(days=370):
                if best is None or d < best:
                    best = d
    return best


def _queries(ticker: str, company: str) -> list[str]:
    name = company.strip() or ticker
    if ticker.upper().endswith((".T", ".N", ".F")) or ticker[:4].isdigit():
        code = ticker.split(".")[0]
        return [f"{code} {name} 決算発表予定日 IR",
                f"{code} 決算発表 予定 site:jpx.co.jp OR TDnet"]
    if ticker.upper().endswith(".TW"):
        return [f"{name} {ticker} 法說會 財務報告 日期 investor relations"]
    return [f"{name} {ticker} investor relations earnings release date",
            f"{ticker} earnings announcement date site:sec.gov OR investor"]


def _urls_from_search(text: str) -> list[str]:
    urls = re.findall(r"https?://[^\s\)\]\>\"']+", text or "")
    seen, out = set(), []
    for u in urls:
        u = u.rstrip(".,;")
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out


def _default_search(query: str) -> str:
    from core.search import search_web
    return search_web(query, max_results=5, topic="finance",
                      search_depth="basic", strict_query=True) or ""


def _default_fetch(url: str) -> str:
    from core.research_fetch import fetch_url
    return fetch_url(url, max_chars=12000) or ""


def _cache_load() -> dict:
    try:
        with open(_CACHE_PATH, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _cache_save(cache: dict) -> None:
    try:
        with open(_CACHE_PATH, "w", encoding="utf-8") as fh:
            json.dump(cache, fh, ensure_ascii=False)
    except OSError:
        pass  # cache is an optimisation, never a failure


def _check_one(ticker: str, company: str, today: date,
               search, fetch) -> dict:
    """One ticker: official date + source URL, or explicit none+estimate."""
    secondary: tuple[date, str] | None = None
    for query in _queries(ticker, company):
        try:
            hits = _urls_from_search(search(query))
        except Exception:
            hits = []
        for url in hits[:4]:
            try:
                page = fetch(url)
            except Exception:
                continue
            found = _extract_official_date(page, today)
            if not found:
                continue
            if _is_primary(url):
                return {"ticker": ticker, "company": company,
                        "official_date": found.isoformat(),
                        "official": True, "source_url": url,
                        "checked": today.isoformat()}
            if secondary is None and not _is_primary(url):
                secondary = (found, url)
        if secondary:
            break
    result = {"ticker": ticker, "company": company, "official": False,
              "official_date": None, "checked": today.isoformat(),
              "note": "офіційної дати не оголошено / не знайдено на "
                      "первинних джерелах (IR, біржа, регулятор)"}
    if secondary:
        result["estimate"] = secondary[0].isoformat()
        result["estimate_source_url"] = secondary[1]
        result["estimate_label"] = ("ОЦІНКА з вторинного календаря, "
                                    "НЕ офіційна дата")
    return result


def earnings_calendar(tickers, companies: str = "", *,
                      today: date | None = None, search=None,
                      fetch=None, use_cache: bool = True) -> str:
    """Batch earnings dates.  tickers: list or comma/space string.
    companies: optional comma list parallel to tickers (names help IR
    search).  Returns one block per ticker with source URL; estimates
    are labelled estimates, absence of an official date is explicit."""
    if isinstance(tickers, str):
        tickers = re.split(r"[,\s]+", tickers.strip())
    tickers = [str(t).strip() for t in (tickers or []) if str(t).strip()]
    if not tickers:
        return "Помилка: не дано жодного тікера."
    names = [n.strip() for n in str(companies or "").split(",")]
    today = today or date.today()
    search = search or _default_search
    fetch = fetch or _default_fetch
    cache = _cache_load() if use_cache else {}
    now = time.time()
    lines, truncated = [], len(tickers) > MAX_BATCH
    for i, ticker in enumerate(tickers[:MAX_BATCH]):
        company = names[i] if i < len(names) else ""
        key = ticker.upper()
        hit = cache.get(key)
        if hit and now - float(hit.get("ts", 0)) < CACHE_TTL_SECONDS:
            row, cached = hit["row"], True
        else:
            row = _check_one(ticker, company, today, search, fetch)
            cache[key] = {"ts": now, "row": row}
            cached = False
        head = f"{ticker}" + (f" ({company})" if company else "")
        if row.get("official"):
            lines.append(
                f"{head}: офіційна дата звіту {row['official_date']}\n"
                f"  джерело: {row['source_url']}\n"
                f"  перевірено {row['checked']}"
                + (" (кеш, до 7 днів)" if cached else ""))
        else:
            block = (f"{head}: офіційної нема — {row.get('note', '')}\n"
                     f"  перевірено {row['checked']}"
                     + (" (кеш, до 7 днів)" if cached else ""))
            if row.get("estimate"):
                block += (f"\n  {row['estimate_label']}: {row['estimate']}\n"
                          f"  джерело оцінки: {row['estimate_source_url']}")
            lines.append(block)
    if use_cache:
        _cache_save(cache)
    if truncated:
        lines.append(f"Увага: за один виклик максимум {MAX_BATCH} тікерів; "
                     f"решта — наступним викликом партіями.")
    return "\n".join(lines)
