"""CFTC Commitments of Traders (COT) positioning, official primary source.

Dataset: Legacy Futures Only on publicreporting.cftc.gov (Socrata id
6dca-aqww). CFTC FAQ: API usable without a token if not overused.
Positions are as of Tuesday close, published the following Friday 15:30 ET,
so the newest row is always several days old -- the report date travels
with every figure and staleness is an explicit warning, never hidden.
Non-commercial = large speculators (funds); net = long - short, computed
in code here, the model never does this arithmetic itself.
"""
from __future__ import annotations

import json
import logging
import os
from datetime import date, datetime, timezone

import httpx

logger = logging.getLogger(__name__)

CFTC_URL = "https://publicreporting.cftc.gov/resource/6dca-aqww.json"

# Contract market codes verified against the dataset's own column list.
MARKETS = {
    "sp500": ("13874A", "E-mini S&P 500 (CME)"),
    "gold": ("088691", "Gold (COMEX)"),
    "euro": ("099741", "Euro FX (CME)"),
    "yen": ("097741", "Japanese Yen (CME)"),
}


def _int(row: dict, field: str) -> int:
    raw = row.get(field)
    if raw is None or raw == "":
        raise ValueError(f"CFTC рядок без поля {field}: цифрам не вірю")
    return int(float(raw))


def parse_cot_rows(market: str, rows: list, today: date | None = None) -> dict:
    """Parse Socrata rows (newest first) into the tool result.
    Raises ValueError with a plain reason when data is unusable."""
    today = today or datetime.now(timezone.utc).date()
    code, label = MARKETS[market]
    if not rows:
        raise ValueError(f"CFTC не повернув жодного рядка по {label} (код {code})")
    parsed = []
    for row in rows:
        if str(row.get("cftc_contract_market_code", "")).strip() != code:
            raise ValueError(
                f"CFTC повернув чужий контракт "
                f"{row.get('cftc_contract_market_code')!r} замість {code}: "
                "цифри не змішую, зупиняюсь")
        report_date = str(row.get("report_date_as_yyyy_mm_dd", ""))[:10]
        try:
            rdate = date.fromisoformat(report_date)
        except ValueError:
            raise ValueError(f"CFTC рядок з поганою датою {report_date!r}")
        oi = _int(row, "open_interest_all")
        nc_long = _int(row, "noncomm_positions_long_all")
        nc_short = _int(row, "noncomm_positions_short_all")
        comm_long = _int(row, "comm_positions_long_all")
        comm_short = _int(row, "comm_positions_short_all")
        if oi <= 0 or min(nc_long, nc_short, comm_long, comm_short) < 0:
            raise ValueError(
                f"CFTC рядок {report_date}: від'ємні позиції або нульовий "
                "open interest, цифрам не вірю")
        parsed.append({
            "report_date": rdate,
            "open_interest": oi,
            "noncomm_long": nc_long,
            "noncomm_short": nc_short,
            "noncomm_net": nc_long - nc_short,
            "comm_net": comm_long - comm_short,
        })
    parsed.sort(key=lambda r: r["report_date"], reverse=True)
    latest = parsed[0]
    prev = parsed[1] if len(parsed) > 1 else None
    age_days = (today - latest["report_date"]).days
    warnings = []
    if age_days > 10:
        warnings.append(
            f"найновіший звіт CFTC за {latest['report_date'].isoformat()} "
            f"({age_days} днів тому): позиції могли змінитися, "
            "повтори це попередження")
    if prev is None:
        warnings.append("попереднього тижня CFTC не повернув: "
                        "зміну за тиждень не рахую")
    return {
        "market": label,
        "contract_code": code,
        "report_date": latest["report_date"].isoformat(),
        "report_age_days": age_days,
        "open_interest_contracts": latest["open_interest"],
        "noncommercial_long": latest["noncomm_long"],
        "noncommercial_short": latest["noncomm_short"],
        "noncommercial_net_contracts": latest["noncomm_net"],
        "noncommercial_net_formula": "net = long - short (некомерційні = "
                                     "великі спекулянти/фонди)",
        "noncommercial_net_pct_of_open_interest": round(
            latest["noncomm_net"] / latest["open_interest"] * 100, 2),
        "commercial_net_contracts": latest["comm_net"],
        "prev_report_date": prev["report_date"].isoformat() if prev else None,
        "noncommercial_net_change_vs_prev": (
            latest["noncomm_net"] - prev["noncomm_net"] if prev else None),
        "source": "CFTC Public Reporting, Legacy Futures Only "
                  "(publicreporting.cftc.gov, dataset 6dca-aqww), "
                  "первинне джерело, без токена; позиції на вівторок, "
                  "публікація у п'ятницю",
        "warnings": warnings,
    }


def fetch_cftc_positioning(market: str = "sp500") -> dict:
    key = (market or "sp500").strip().lower()
    if key not in MARKETS:
        raise ValueError(
            f"невідомий ринок {market!r}: доступні {', '.join(MARKETS)}")
    code, _ = MARKETS[key]
    proxy = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
    verify = os.environ.get("SSL_CERT_FILE") or True
    try:
        with httpx.Client(trust_env=False, proxy=proxy, verify=verify,
                          timeout=20) as client:
            resp = client.get(CFTC_URL, params={
                "cftc_contract_market_code": code,
                "$order": "report_date_as_yyyy_mm_dd DESC",
                "$limit": "8",
            })
        resp.raise_for_status()
        rows = resp.json()
    except Exception as exc:
        raise RuntimeError(f"CFTC API не відповів по {key}: {exc}") from exc
    if not isinstance(rows, list):
        raise RuntimeError(f"CFTC API повернув не список по {key}: {rows!r:.200}")
    return parse_cot_rows(key, rows)


def cftc_positioning(market: str = "sp500") -> str:
    """Tool entry point: JSON text for the model, or an explicit error."""
    try:
        return json.dumps(fetch_cftc_positioning(market),
                          ensure_ascii=False, indent=1)
    except (ValueError, RuntimeError) as exc:
        logger.warning("cftc_positioning(%s) failed: %s", market, exc)
        return (f"Помилка CFTC: {exc}. Цифри позицій не вигадуй і не бери "
                "з агрегаторів без позначки «неперевірено», скажи Руслані чесно.")
