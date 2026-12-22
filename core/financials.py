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
    payload = r.json()
    data = payload.get("data") or []
    snapshot = (payload.get("meta") or {}).get("latest_shares_snapshot") or {}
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
            "shares": (snapshot.get("shares_outstanding_excluding_treasury")
                       or pick("float_shares", "shares_issued")),
            "period": pick("fiscal_year", "period_end", "fiscal_period_end"),
            "net_income": pick("net_income"), "eps": pick("eps"),
            "revenue": pick("revenue", "net_sales", "sales"),
            "ocf": pick("operating_cash_flow", "cash_flow_from_operations"),
            "capex": pick("capex", "capital_expenditures"),
            "flow_period": pick("fiscal_year", "period_end"),
            "filed": None,
            "balance_currency": "JPY", "form": None,
            "source": "EDINET DB (офіційні звіти EDINET)"}

def _sec(ticker: str, prefer_currency: str | None = None) -> dict:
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
        """Return (value dict, unit). Prefer the price currency unit when
        SEC gives the balance in two currencies (e.g. MOMO: CNY and USD);
        flattening units blindly picks whichever comes first."""
        units = facts.get(taxonomy, {}).get(tag, {}).get("units", {})
        if prefer_currency and prefer_currency in units:
            units = {prefer_currency: units[prefer_currency]}
        best, best_unit = {}, None
        for unit, vals in units.items():
            # Latest balance wins, quarterly included (10-Q/6-K).
            # Annual-only gave stale NCAV (MOMO, 16 Dec 2026).
            pool = vals
            if not pool:
                continue
            # Latest end; on a tie the latest filing wins (restatements
            # and comparative columns repeat the same period end).
            v = max(pool, key=lambda x: (x.get("end", ""),
                                         x.get("filed", "")))
            if (v.get("end", ""), v.get("filed", "")) > \
                    (best.get("end", ""), best.get("filed", "")):
                best, best_unit = v, unit
        return best, best_unit
    def latest_duration(tags, taxonomy="us-gaap"):
        """Income/cash-flow facts are durations (start..end), often YTD
        cumulative. For DCF we need the full fiscal year: prefer facts
        spanning >300 days, latest end; fall back to latest end overall.
        Returns (fact dict, unit)."""
        from datetime import date
        best, best_unit, best_key = {}, None, None
        for tag in tags:
            units = facts.get(taxonomy, {}).get(tag, {}).get("units", {})
            if prefer_currency and prefer_currency in units:
                units = {prefer_currency: units[prefer_currency]}
            for unit, vals in units.items():
                for v in vals:
                    try:
                        d0 = date.fromisoformat(v["start"]); d1 = date.fromisoformat(v["end"])
                        days = (d1 - d0).days
                    except Exception:
                        continue
                    key = (1 if days > 300 else 0, v.get("end", ""), days)
                    if best_key is None or key > best_key:
                        best, best_unit, best_key = v, unit, key
            if best:
                break
        return best, best_unit
    def annual_series(tags, taxonomy="us-gaap"):
        """Full-year facts per period end, latest filing wins per end
        (comparative columns repeat the same year). Last 5 years.
        Returns {end: val}. Tags merge per period end, earlier tag in
        the list wins that end: companies switch capex tags over years
        (APD), first-tag-only would cut the series short."""
        from datetime import date
        merged = {}
        for tag in tags:
            units = facts.get(taxonomy, {}).get(tag, {}).get("units", {})
            if prefer_currency and prefer_currency in units:
                units = {prefer_currency: units[prefer_currency]}
            by_end = {}
            for vals in units.values():
                for v in vals:
                    try:
                        days = (date.fromisoformat(v["end"])
                                - date.fromisoformat(v["start"])).days
                    except Exception:
                        continue
                    if days <= 300 or v.get("val") is None:
                        continue
                    old = by_end.get(v["end"])
                    if old is None or v.get("filed", "") > old.get("filed", ""):
                        by_end[v["end"]] = v
            for e, v in by_end.items():
                merged.setdefault(e, v["val"])
        return {e: merged[e] for e in sorted(merged)[-5:]}
    # Foreign private issuers (20-F) file IFRS, not us-gaap: the whole
    # us-gaap shelf is empty (Spotify, 21 Dec 2026). Universal rule:
    # if us-gaap current assets are missing and ifrs-full exists, read
    # the same concepts from ifrs-full. Annual only — quarters are 6-K
    # press releases, usually untagged, so balance can be ~a year old;
    # date and currency are named in the output, never assumed USD.
    ifrs = not facts.get("us-gaap", {}).get("AssetsCurrent") \
        and bool(facts.get("ifrs-full"))
    tax = "ifrs-full" if ifrs else "us-gaap"
    ca, ca_unit = latest(tax, "CurrentAssets" if ifrs else "AssetsCurrent")
    tl, tl_unit = latest(tax, "Liabilities")
    tl_note = None
    if tl.get("val") is None:
        # Universal fallback, no company exceptions: many filers never
        # tag total Liabilities (Merck, 21 Dec 2026 — only Assets and
        # equity), so NCAV/DCF debt came back "no data" though the
        # balance itself is complete. Derive, same period end only:
        # current + noncurrent, else total assets - equity. Mixing
        # period ends would invent a balance that never existed.
        cur_tag, non_tag = (("CurrentLiabilities", "NoncurrentLiabilities")
                            if ifrs else
                            ("LiabilitiesCurrent", "LiabilitiesNoncurrent"))
        cur, cur_unit = latest(tax, cur_tag)
        non, _ = latest(tax, non_tag)
        if cur.get("val") is not None and non.get("val") is not None \
                and cur.get("end") == non.get("end"):
            tl = {**cur, "val": cur["val"] + non["val"]}
            tl_unit = cur_unit
            tl_note = (f"усі зобов'язання = поточні + непоточні = "
                       f"{cur['val']:.0f} + {non['val']:.0f} = "
                       f"{tl['val']:.0f} (тег Liabilities відсутній)")
        else:
            assets, assets_unit = latest(tax, "Assets")
            equity, _ = {}, None
            for eq_tag in (["Equity"] if ifrs else
                           ["StockholdersEquityIncludingPortionAttributable"
                            "ToNoncontrollingInterest",
                            "StockholdersEquity"]):
                equity, _ = latest(tax, eq_tag)
                if equity.get("val") is not None \
                        and equity.get("end") == assets.get("end"):
                    break
            if assets.get("val") is not None \
                    and equity.get("val") is not None \
                    and assets.get("end") == equity.get("end"):
                tl = {**assets, "val": assets["val"] - equity["val"]}
                tl_unit = assets_unit
                tl_note = (f"усі зобов'язання = усі активи - власний "
                           f"капітал = {assets['val']:.0f} - "
                           f"{equity['val']:.0f} = {tl['val']:.0f} "
                           f"(тег Liabilities відсутній)")
    # Shares outstanding, priority order, first hit wins — tags are
    # never summed: dei cover count and us-gaap balance-sheet count
    # describe the same shares (all classes together in companyfacts,
    # which carries undimensioned totals), so adding them, or adding
    # Issued to Outstanding, double-counts. Coinbase (21 Dec 2026)
    # has no dei tag in companyfacts at all — its Class A/B cover
    # counts are dimensional — but us-gaap CommonStockSharesOutstanding
    # gives the total. Never weighted-average shares for NCAV: that
    # field is for EPS. No fact -> shares None, reported honestly.
    sh, sh_tag = {}, None
    for taxonomy, tag in (("dei", "EntityCommonStockSharesOutstanding"),
                          ("us-gaap", "CommonStockSharesOutstanding"),
                          ("ifrs-full", "NumberOfSharesOutstanding")):
        cand, _ = latest(taxonomy, tag)
        if cand.get("val"):
            sh, sh_tag = cand, f"{taxonomy}:{tag}"
            break
    if not sh:
        issued, _ = latest("us-gaap", "CommonStockSharesIssued")
        if issued.get("val"):
            treasury, _ = latest("us-gaap", "TreasuryStockShares")
            # Issued includes treasury shares; subtract only a treasury
            # count for the same period end, else the mix is false.
            if treasury.get("val") and \
                    treasury.get("end") == issued.get("end"):
                sh = {**issued, "val": issued["val"] - treasury["val"]}
                sh_tag = ("us-gaap:CommonStockSharesIssued"
                          "-TreasuryStockShares")
            elif not treasury.get("val"):
                sh, sh_tag = issued, "us-gaap:CommonStockSharesIssued"
    if ifrs:
        ni, _ = latest_duration(
            ["ProfitLossAttributableToOwnersOfParent", "ProfitLoss"], tax)
        eps, _ = latest_duration(["DilutedEarningsLossPerShare"], tax)
        rev, _ = latest_duration(["Revenue"], tax)
        ocf_tags = ["CashFlowsFromUsedInOperatingActivities"]
        capex_tags = ["PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities"]
        sbc_tags = ["ExpenseFromSharebasedPaymentTransactionsWithEmployees",
                    "AdjustmentsForSharebasedPayments"]
    else:
        ni, _ = latest_duration(["NetIncomeLoss"])
        eps, _ = latest_duration(["EarningsPerShareDiluted"])
        rev, _ = latest_duration(["RevenueFromContractWithCustomerExcludingAssessedTax",
                                  "Revenues", "SalesRevenueNet"])
        ocf_tags = ["NetCashProvidedByUsedInOperatingActivities",
                    "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"]
        capex_tags = ["PaymentsToAcquirePropertyPlantAndEquipment",
                      "PaymentsToAcquireProductiveAssets"]
        sbc_tags = ["ShareBasedCompensation",
                    "AllocatedShareBasedCompensationExpense"]
    ocf, _ = latest_duration(ocf_tags, tax)
    capex, _ = latest_duration(capex_tags, tax)
    # FCF history: one bad/peak-capex year must not be the whole DCF
    # base (MSFT capex peak, APD trough year, 21 Dec 2026). Show last
    # year and 5-year average; cautious base is the lower of the two,
    # so neither a peak year nor real deterioration is hidden.
    ocf_hist = annual_series(ocf_tags, tax)
    capex_hist = annual_series(capex_tags, tax)
    fcf_hist = [{"end": e, "fcf": ocf_hist[e] - capex_hist[e]}
                for e in sorted(ocf_hist) if e in capex_hist][-5:]
    fcf_avg = (sum(x["fcf"] for x in fcf_hist) / len(fcf_hist)
               if fcf_hist else None)
    fcf_last = fcf_hist[-1]["fcf"] if fcf_hist else None
    fcf_base = (min(fcf_last, fcf_avg)
                if fcf_last is not None and fcf_avg is not None else None)
    # Earnings quality + SBC (21 Dec 2026): headline FCF overstates
    # owner cash when staff are paid in shares — SBC is a real cost
    # to owners, added back in OCF. Show FCF and FCF after SBC side
    # by side; DCF cautious base after SBC is the lower of its last
    # year and its average, same rule as FCF. Missing SBC stays
    # missing, never zero. Cash conversion OCF/NI and accruals
    # NI-OCF show whether profit is cash or paper.
    sbc, _ = latest_duration(sbc_tags, tax)
    sbc_hist = annual_series(sbc_tags, tax)
    fcf_sbc_hist = [{"end": x["end"], "fcf": x["fcf"] - sbc_hist[x["end"]],
                     "sbc": sbc_hist[x["end"]]}
                    for x in fcf_hist if x["end"] in sbc_hist]
    fcf_sbc_avg = (sum(x["fcf"] for x in fcf_sbc_hist) / len(fcf_sbc_hist)
                   if fcf_sbc_hist else None)
    fcf_sbc_last = fcf_sbc_hist[-1]["fcf"] if fcf_sbc_hist else None
    fcf_sbc_base = (min(fcf_sbc_last, fcf_sbc_avg)
                    if fcf_sbc_last is not None
                    and fcf_sbc_avg is not None else None)
    ta, _ = latest(tax, "Assets")
    # Dilution: same shares tag series, latest vs ~1 year earlier.
    # Prefer balance-sheet period ends (us-gaap/ifrs), cover counts
    # (dei) only as fallback; never mix tags in one comparison.
    dilution = None
    for taxonomy, tag in (("us-gaap", "CommonStockSharesOutstanding"),
                          ("ifrs-full", "NumberOfSharesOutstanding"),
                          ("dei", "EntityCommonStockSharesOutstanding")):
        units = facts.get(taxonomy, {}).get(tag, {}).get("units", {})
        by_end = {}
        for vals in units.values():
            for v in vals:
                if v.get("val") and v.get("end"):
                    old = by_end.get(v["end"])
                    if old is None or v.get("filed", "") > old.get("filed", ""):
                        by_end[v["end"]] = v
        if len(by_end) < 2:
            continue
        from datetime import date as _date
        ends = sorted(by_end)
        last_end = ends[-1]
        try:
            d_last = _date.fromisoformat(last_end)
        except Exception:
            continue
        prior = [e for e in ends[:-1]
                 if 300 <= (d_last - _date.fromisoformat(e)).days <= 430]
        if not prior:
            continue
        pe = prior[-1]
        cand = {"tag": f"{taxonomy}:{tag}", "end": last_end,
                "shares": by_end[last_end]["val"], "prior_end": pe,
                "prior_shares": by_end[pe]["val"]}
        # Freshest series wins: SPOT ifrs shares stop in 2023 while
        # dei cover counts are current (21 Dec 2026 live check).
        if dilution is None or cand["end"] > dilution["end"]:
            dilution = cand
    return {"current_assets": ca.get("val"), "total_liabilities": tl.get("val"),
            "liabilities_note": tl_note,
            "net_income": ni.get("val"), "eps": eps.get("val"),
            "shares": sh.get("val"), "shares_tag": sh_tag,
            "shares_period": sh.get("end"), "shares_form": sh.get("form"),
            "shares_filed": sh.get("filed"), "period": ca.get("end"),
            "balance_currency": ca_unit if ca_unit == tl_unit else None,
            "form": ca.get("form"), "filed": ca.get("filed"),
            "revenue": rev.get("val"), "ocf": ocf.get("val"),
            "capex": capex.get("val"),
            "flow_period": (f"{ocf.get('start')}..{ocf.get('end')}"
                            if ocf.get("start") else None),
            "flow_form": ocf.get("form"), "flow_filed": ocf.get("filed"),
            "fcf_hist": fcf_hist, "fcf_avg": fcf_avg,
            "fcf_base": fcf_base,
            "sbc": sbc.get("val"), "sbc_period":
                (f"{sbc.get('start')}..{sbc.get('end')}"
                 if sbc.get("start") else None),
            "fcf_sbc_hist": fcf_sbc_hist, "fcf_sbc_avg": fcf_sbc_avg,
            "fcf_sbc_base": fcf_sbc_base,
            "total_assets": ta.get("val"), "dilution": dilution,
            "ifrs": ifrs,
            "source": "SEC EDGAR XBRL" + (" (IFRS, форма 20-F)" if ifrs else "")}

def company_financials(symbol: str) -> str:
    sym = symbol.strip().upper()
    price, currency = _price(sym)
    try:
        if sym.endswith(".TW"):
            from core.taiwan_netnet import taiwan_company
            d = taiwan_company(sym[:-3])
        elif sym.endswith(".T"):
            d = _japan(sym[:-2])
        else:
            d = _sec(sym, currency)
    except Exception as e:
        return f"Не вдалося отримати баланс {sym}: {e}"
    if d.get("error"):
        return d["error"]
    ca, tl, sh = d["current_assets"], d["total_liabilities"], d["shares"]
    bal_ccy = d.get("balance_currency")
    lines = [f"{d.get('name') or sym} ({sym}): ціна {price} {currency}"]
    # Self-check: warn loudly when the balance is stale (>120 days).
    try:
        from datetime import date
        y, m, dd = map(int, str(d["period"])[:10].split("-"))
        age = (date.today() - date(y, m, dd)).days
        if age > 120:
            lines.append(f"УВАГА: баланс старий, {d['period']}, йому {age} днів. "
                         "NCAV по ньому може бути неактуальний, скажи про це Руслані.")
    except Exception:
        pass
    if d.get("ifrs"):
        lines.append("Іноземний емітент, IFRS: дані тільки річні (20-F), "
                     "квартали 6-K зазвичай без міток. Баланс може бути "
                     "майже річної давнини, дату і валюту називай Руслані.")
    lines += [
             f"Баланс, період {d['period']}"
             + (f", форма {d.get('form')}, подано {d.get('filed')}"
                if d.get('form') else "")
             + f", валюта балансу {bal_ccy}: "
             f"оборотні активи {ca}, усі зобов'язання {tl}"
             + (f" ({d['liabilities_note']})"
                if d.get('liabilities_note') else "")
             + f", акцій {sh}"
             + (f" (тег {d['shares_tag']}, дата {d.get('shares_period')}"
                f", форма {d.get('shares_form')}"
                f", подано {d.get('shares_filed')})"
                if d.get('shares_tag') else ""),
             f"Чистий прибуток {d.get('net_income')}, EPS {d.get('eps')}",
             f"Виручка {d.get('revenue')}, період потоків {d.get('flow_period')}"
             + (f", форма {d.get('flow_form')}, подано {d.get('flow_filed')}"
                if d.get('flow_form') else ""),
             (f"Грошовий потік: операційний (OCF) {d.get('ocf')}, "
              f"капітальні витрати (capex) {d.get('capex')}, "
              f"вільний потік FCF = OCF - capex = {d['ocf'] - d['capex']}"
              if d.get('ocf') is not None and d.get('capex') is not None
              else "Грошовий потік: нема даних у джерелі, FCF не рахую, "
                   "не вигадуй."),
             ]
    hist = d.get("fcf_hist") or []
    if hist:
        vals = [x["fcf"] for x in hist]
        lines.append(
            "FCF по роках (рік = кінець періоду): "
            + ", ".join(f"{x['end'][:4]}: {x['fcf']:.0f}" for x in hist))
        lines.append(
            f"Середнє FCF за {len(vals)} р. = "
            f"({' + '.join(f'{v:.0f}' for v in vals)}) / {len(vals)} "
            f"= {d['fcf_avg']:.0f}")
        lines.append(
            f"Бази DCF: останній рік {vals[-1]:.0f}, середнє "
            f"{d['fcf_avg']:.0f}. Обережна база = менше з двох = "
            f"{d['fcf_base']:.0f}. Покажи Руслані обидві бази, DCF рахуй "
            f"з обережної, різницю між базами назви вголос."
            + (" Обережна база від'ємна: DCF з неї не має сенсу, "
               "скажи чесно, не рахуй цінність з від'ємного потоку."
               if d['fcf_base'] is not None and d['fcf_base'] <= 0 else ""))
    # Earnings quality lines: only when SEC path supplied them
    # (Japan dict has no such keys -> lines stay absent, honest).
    if "sbc" in d:
        if d.get("sbc") is not None and d.get("ocf") is not None \
                and d.get("capex") is not None:
            fcf_now = d["ocf"] - d["capex"]
            lines.append(
                f"Оплата акціями (SBC) {d['sbc']:.0f}, період "
                f"{d.get('sbc_period')}. FCF після SBC = FCF - SBC = "
                f"{fcf_now:.0f} - {d['sbc']:.0f} = {fcf_now - d['sbc']:.0f}. "
                f"Покажи Руслані обидва FCF: звичайний і після SBC.")
        else:
            lines.append("Оплата акціями (SBC): нема даних у джерелі, "
                         "FCF після SBC не рахую, не вигадуй і не бери нуль.")
        shist = d.get("fcf_sbc_hist") or []
        if shist:
            svals = [x["fcf"] for x in shist]
            lines.append(
                "FCF після SBC по роках: "
                + ", ".join(f"{x['end'][:4]}: {x['fcf']:.0f}"
                            for x in shist)
                + f". Середнє за {len(svals)} р. = "
                f"({' + '.join(f'{v:.0f}' for v in svals)}) / {len(svals)} "
                f"= {d['fcf_sbc_avg']:.0f}. Обережна база DCF після SBC "
                f"= менше з останнього року і середнього = "
                f"{d['fcf_sbc_base']:.0f}. DCF рахуй з обережної бази "
                f"після SBC, звичайну базу теж назви, різницю покажи вголос."
                + (" База після SBC від'ємна: DCF з неї не має сенсу, "
                   "скажи чесно."
                   if d['fcf_sbc_base'] is not None
                   and d['fcf_sbc_base'] <= 0 else ""))
        ni_v, ocf_v = d.get("net_income"), d.get("ocf")
        if ni_v is not None and ocf_v is not None:
            if ni_v > 0:
                lines.append(
                    f"Якість прибутку: перетворення в готівку = OCF / "
                    f"чистий прибуток = {ocf_v:.0f} / {ni_v:.0f} = "
                    f"{ocf_v / ni_v:.2f} (близько або вище 1 — прибуток "
                    f"підкріплений готівкою, сильно нижче — папір).")
            else:
                lines.append(
                    "Якість прибутку: чистий прибуток не додатний, "
                    "перетворення OCF/прибуток не має сенсу, не рахую.")
            acc = ni_v - ocf_v
            line = (f"Нарахування (accruals) = чистий прибуток - OCF = "
                    f"{ni_v:.0f} - {ocf_v:.0f} = {acc:.0f}")
            if d.get("total_assets"):
                line += (f"; до всіх активів = {acc:.0f} / "
                         f"{d['total_assets']:.0f} = "
                         f"{acc / d['total_assets']:.3f} "
                         f"(велике додатне — прибуток випереджає готівку)")
            lines.append(line + ".")
        dil = d.get("dilution")
        if dil:
            chg = dil["shares"] - dil["prior_shares"]
            lines.append(
                f"Розмивання: акцій {dil['prior_shares']:.0f} на "
                f"{dil['prior_end']} -> {dil['shares']:.0f} на "
                f"{dil['end']} (тег {dil['tag']}); зміна = "
                f"{chg:+.0f} = {chg / dil['prior_shares'] * 100:+.2f}% "
                f"за рік (додатне — власника розмивають, від'ємне — "
                f"викуп працює на власника).")
        else:
            lines.append("Розмивання: нема двох порівнянних дат акцій "
                         "в одному тезі, зміну за рік не рахую.")
    lines.append(f"Джерело: {d['source']}; ціна Yahoo Finance")
    if ca and tl and sh and price:
        ncav = (ca - tl) / sh
        if ncav <= 0:
            lines.append("NCAV від'ємний.")
        elif bal_ccy != currency:
            # Never divide a price in one currency by NCAV in another:
            # that produced MOMO price/NCAV = 0.19 (USD price / CNY NCAV).
            lines.append(
                f"NCAV на акцію = {ncav:.2f} {bal_ccy}. Ціна/NCAV НЕ рахую: "
                f"баланс у {bal_ccy}, ціна в {currency}. У таблицю відношення "
                f"не записуй, пиши «нема даних» до перерахунку валюти.")
        elif d.get("form") == "20-F":
            # Foreign issuer: balance shares are ordinary shares, the US
            # price is per ADS. Without the ADS ratio the ratio is false.
            lines.append(
                f"NCAV на звичайну акцію = {ncav:.2f} {bal_ccy}. Ціна/NCAV НЕ "
                f"рахую: ціна в США за ADS, а акції в балансі звичайні, "
                f"потрібен коефіцієнт ADS. У таблицю відношення не записуй, "
                f"пиши «нема даних» до коефіцієнта ADS.")
        else:
            lines.append(f"NCAV на акцію = {ncav:.2f} {currency}; "
                         f"ціна/NCAV = {price / ncav:.2f}")
    else:
        lines.append("Чогось бракує для NCAV — цифри вище, рахуй чесно.")
    from core.abbreviations import append_notes
    return append_notes("\n".join(lines))
