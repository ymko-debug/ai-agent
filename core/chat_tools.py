"""Tools in the chat model's hands: prices, sheet record, corrections.

The model decides when to call them from natural language. Code validates
arguments; numbers for the sheet come from the model only as text fields,
and the write goes to the «Відсів агента» tab only (sheet_results).
"""
from __future__ import annotations
import json, logging
from datetime import date
logger = logging.getLogger(__name__)

TOOLS = [
 {"type":"function","function":{"name":"check_prices",
  "description":"Check current prices of all watchlist companies against Ruslana's buy-price marks (from her sheet + seeded marks). Use when she asks about prices or who is below the buy mark.",
  "parameters":{"type":"object","properties":{}}}},
 {"type":"function","function":{"name":"record_screening_result",
  "description":"Append one row to the «Відсів агента» tab in Ruslana's Google Sheet. Use when she asks to record/save a screening result or summary about a company. Only fill fields you actually know; use 'нема даних' otherwise. Never invent numbers.",
  "parameters":{"type":"object","properties":{
    "company":{"type":"string"},"ticker":{"type":"string"},
    "price":{"type":"string"},"pe":{"type":"string"},
    "loss_years":{"type":"string"},
    "verdict":{"type":"string","description":"проходить / спостерігати / відмова"},
    "trouble":{"type":"string","description":"біда зовні чи всередині, коротко"},
    "source":{"type":"string"}},
   "required":["company","verdict"]}}},
 # Query limit below must equal core.search.TAVILY_QUERY_LIMIT (test-enforced).
 {"type":"function","function":{"name":"web_search",
  "description":"Search the web for current facts. Query: SHORT English keywords, max 200 chars, never the whole task; several angles = several searches; junk results (crypto blogs, sellers) = reformulate or exclude_domains, do not stop. include_domains for primary/reputable sources (sec.gov, reuters.com, company IR), topic finance/news, time_range day/week/month/year, search_depth advanced for research. Then fetch_url to READ a promising page; snippets alone are not evidence. Figures only from primary sources with link and date; secondary labelled secondary; never invent figures.",
  "parameters":{"type":"object","properties":{"query":{"type":"string"},"max_results":{"type":"integer"},"include_domains":{"type":"array","items":{"type":"string"}},"exclude_domains":{"type":"array","items":{"type":"string"}},"topic":{"type":"string","enum":["general","news","finance"]},"time_range":{"type":"string","enum":["day","week","month","year"]},"search_depth":{"type":"string","enum":["basic","advanced"]}},"required":["query"]}}},
 {"type":"function","function":{"name":"fetch_url",
  "description":"Read one public web page (GET only, no login/forms): company IR, Reuters, regulator, exchange. Returns extracted text with Source URL. Use after web_search to read the actual page instead of snippets. Figures from it still need source level named; primary preferred, secondary labelled with date.",
  "parameters":{"type":"object","properties":{"url":{"type":"string"},"max_chars":{"type":"integer"}},"required":["url"]}}},
 {"type":"function","function":{"name":"edgar_read",
  "description":"Read one SEC filing document from a sec.gov/Archives link (from edgar_filings/edgar_search). With phrase: up to 5 context windows around matches (segment revenue, market disclosure, risk). Without phrase: first 12000 chars. Primary source; cite the link beside figures.",
  "parameters":{"type":"object","properties":{"url":{"type":"string"},"phrase":{"type":"string"}},"required":["url"]}}},
 {"type":"function","function":{"name":"company_financials",
  "description":"Balance sheet for NCAV plus cash flow for DCF: current assets, total liabilities, shares, price, NCAV per share, revenue, operating cash flow (OCF), capex, free cash flow FCF = OCF - capex for the last full year, plus the 5-year FCF series with years, the 5-year average and a cautious DCF base = lower of last year and 5-year average. For DCF show Ruslana BOTH bases, calculate from the cautious base, and name the difference aloud; one peak-capex or trough year alone is not the base. Also earnings quality: share-based compensation (SBC), FCF after SBC = FCF - SBC with its own cautious base (DCF from that, show both FCF values), cash conversion OCF/net income, accruals = net income - OCF, and shares dilution year change. Missing SBC stays missing, never zero. Latest period and filing date. Japan tickers like 2193.T via EDINET DB, US tickers via SEC EDGAR; foreign issuers on NYSE/NASDAQ (20-F, IFRS tags) are read too, annual data only, currency and balance date named — repeat that warning. Use this instead of web search for financial numbers. Abbreviations in your answer to Ruslana: expand each at first use with a short plain-Ukrainian explanation or formula (tool output already carries notes — pass them on, do not drop them).",
  "parameters":{"type":"object","properties":{"symbol":{"type":"string"}},"required":["symbol"]}}},
 {"type":"function","function":{"name":"europe_financials",
  "description":"European company annual-report financials from ESEF via filings.xbrl.org (free, no key): balance, revenue, net income, operating cash flow (OCF), capex, free cash flow FCF = OCF - capex, period and publication date. Lookup by company NAME or LEI, never ticker. Annual reports only, repository incomplete, Germany absent. A concept the company did not tag is explicitly missing, never zero; repeat that honestly. Use for European companies instead of web search for financial numbers. Abbreviations in your answer to Ruslana: expand each at first use with a short plain-Ukrainian explanation or formula (tool output already carries notes — pass them on, do not drop them).",
  "parameters":{"type":"object","properties":{"query":{"type":"string","description":"company name or LEI"}},"required":["query"]}}},
 {"type":"function","function":{"name":"price_history",
  "description":"Price history and dividends for ONE ticker WITH exchange suffix (e.g. LULU, 2193.T, 1999.F for SAITA Fukuoka, 5979.N Nagoya): last close with date, min/max over 1y and 2y with dates, dividends (date, amount per share; empty list means none paid), splits, trading days, source and request time, plus compact fields computed in code: ma50/ma200 (50/200-day average close), above_ma50/above_ma200 (last close above that average, for market breadth on a fixed sample with date and composition), ret_1m_pct/ret_3m_pct/ret_6m_pct (percent return over ~21/63/126 trading days; sector relative strength = sector ETF ret minus SPY ret). Too few trading days -> that field is null with a warning, never a short average. Yahoo Finance chart range=2y; closes are split-adjusted by Yahoo. Use when Ruslana asks how a price moved over a year/two, its range, or dividend history. No data is an explicit error, never zeros; stale last close carries a warning, repeat it.",
  "parameters":{"type":"object","properties":{"symbol":{"type":"string"}},"required":["symbol"]}}},
 {"type":"function","function":{"name":"cftc_positioning",
  "description":"CFTC Commitments of Traders positioning from the OFFICIAL primary source (publicreporting.cftc.gov, Legacy Futures Only dataset 6dca-aqww, no token): non-commercial (large speculators/funds) long, short, net = long - short computed in code, net as % of open interest, change vs previous report, commercial net, report date and age. Positions are as of Tuesday, published Friday, so repeat the report date and any staleness warning. market: sp500 (default, E-mini S&P 500), gold, euro, yen. Use for the capital-flows/CFTC block of the night report instead of web search or aggregators; if the tool errors, say so honestly, never invent positioning figures.",
  "parameters":{"type":"object","properties":{"market":{"type":"string","enum":["sp500","gold","euro","yen"]}}}}},
 {"type":"function","function":{"name":"list_memory",
  "description":"Show what is stored in your memory, grouped by shelf (user/agent/task/research/corrections). Use when Ruslana asks what you remember or to show memory.",
  "parameters":{"type":"object","properties":{}}}},
 {"type":"function","function":{"name":"write_note",
  "description":"Write or update your own note (your notes file). Use for lessons, conclusions, plans. Key is a short topic slug, value the note text. You manage these yourself without asking.",
  "parameters":{"type":"object","properties":{"key":{"type":"string"},"value":{"type":"string"}},"required":["key","value"]}}},
 {"type":"function","function":{"name":"read_notes",
  "description":"Read your own notes.",
  "parameters":{"type":"object","properties":{}}}},
 {"type":"function","function":{"name":"delete_memory",
  "description":"Delete memory records by namespace (whole shelf) or one key. Only when Ruslana explicitly asks to clean/delete memory. Protected shelves corrections/notes/skills can never be deleted; user shelf only one exact key at a time, never whole.",
  "parameters":{"type":"object","properties":{"namespace":{"type":"string"},"key":{"type":"string"}},"required":["namespace"]}}},
 {"type":"function","function":{"name":"read_screening_sheet",
  "description":"Read rows of a tab in one of Ruslana's Google Sheets to verify what is actually recorded before reporting. Every line carries its real sheet row number ('рядок 15: …', empty rows shown as '(порожній)') -- use those numbers for edit_sheet ranges, never guess row order or count lines yourself. No arguments reads the 'Відсів агента' tab of the net-net file, where screening lives. file is a NAME from the allowlist only ('net-net' for the screening file «Net-net — ранній Баффет», 'головна' for the main sheet, or 'паперовий портфель' for the separate paper-portfolio file, whose tab defaults to 'Аркуш1'); never pass a spreadsheet ID. tab optionally names another tab in that file.",
  "parameters":{"type":"object","properties":{
    "file":{"type":"string","enum":["головна","паперовий портфель","net-net"]},
    "tab":{"type":"string"}}}}},
 {"type":"function","function":{"name":"write_skill",
  "description":"Write or update your own skill: a step-by-step procedure you follow for a recurring task. Key is a short name, value the procedure text. You develop these yourself.",
  "parameters":{"type":"object","properties":{"key":{"type":"string"},"value":{"type":"string"}},"required":["key","value"]}}},
 {"type":"function","function":{"name":"read_skill",
  "description":"Read one of your skills by name before doing that task.",
  "parameters":{"type":"object","properties":{"key":{"type":"string"}},"required":["key"]}}},
 {"type":"function","function":{"name":"screen_companies",
  "description":"Screen Japanese listed companies for net-net candidates via EDINET DB screener (net_cash_ratio = NCAV / market cap; >=1 price below NCAV, >=1.5 Graham buy zone). Returns candidates; verify each with company_financials at live price before recording.",
  "parameters":{"type":"object","properties":{"min_ratio":{"type":"number"}},"required":[]}}},
 {"type":"function","function":{"name":"screen_us_companies",
  "description":"Screen US listed companies for net-net candidates via free SEC EDGAR frames (bulk XBRL, no key): gates in code NCAV>0, profitable last full year, then live Yahoo price with price/NCAV<=1. Returns candidates with formula shown; verdict is only observe, never buy from a screener. Verify each with company_financials (ADS ratio, currency, balance date) before recording with record_screening_result verdict спостерігати.",
  "parameters":{"type":"object","properties":{"limit":{"type":"integer"}},"required":[]}}},
 {"type":"function","function":{"name":"screen_taiwan_companies",
  "description":"Screen Taiwan listed companies for net-net candidates via free TWSE OpenAPI (no key): general/mixed industries only, gates in code NCAV>0, parent net income year-to-date >0, closing price/NCAV<=1, formula shown. Latest quarter only: loss-year history NOT verified, check separately before recording. Verdict only observe, never buy from a screener; verify each with company_financials (code.TW) before recording.",
  "parameters":{"type":"object","properties":{"limit":{"type":"integer"}},"required":[]}}},
 {"type":"function","function":{"name":"screen_special_situations",
  "description":"Monitor special situations: recent SEC 8-K merger/spin-off/liquidation events, narrow exact-phrase filter, small caps only (market cap up to $2bn, unknown cap excluded). Candidates unverified: deal price, closing date and risk only from the filing. No buy verdict ever.",
  "parameters":{"type":"object","properties":{"days":{"type":"integer"},"limit":{"type":"integer"}},"required":[]}}},
 {"type":"function","function":{"name":"screen_events",
  "description":"Monitor all four event types: SEC EDGAR narrow scan for lock-up expirations (424B4), merger arbitrage (8-K/DEFM14A), spin-offs (Form 10-12B/8-K); index changes are monitored separately weekly. Large events only, flow over one day of average volume when computable, unknown flow explicit. Candidates unverified, recorded to «Події — монітор» tab on weekly scan. No buy verdict ever.",
  "parameters":{"type":"object","properties":{"days":{"type":"integer"}},"required":[]}}},
 {"type":"function","function":{"name":"scan_event_calendar",
  "description":"Advanced event-driven scan (calendar first): EDGAR forms beyond the four-type monitor (tender SC TO-T/SC TO-I, S-4, activist SC 13D, strategic alternatives, asset sale, special dividend, liquidation, going concern, dilution 424B5), ClinicalTrials.gov phase 2/3 primary-completion windows, UK possible offers with Rule 2.6 deadlines. Candidates unverified, sponsor ticker never guessed, UK snippets are leads until RNS is read. Journal fields (probability range A/B/C, scenarios EV, bear loss, falsification, review T-30/T-7/T-1/event/+30, calibration) are recorded with candidates in «Події — монітор». An event never overrides the gates. No buy verdict ever.",
  "parameters":{"type":"object","properties":{"days":{"type":"integer"}},"required":[]}}},
 {"type":"function","function":{"name":"record_special_situation",
  "description":"Record one verified special situation into «Особливі ситуації» tab: company, ticker, event type, deal price, expected closing, risk, source (the 8-K). Market price is fetched live in code and stamped today, never pass a remembered price; spread outside -20%..+50% is rejected as data error, not recorded. Spread and annualized computed in code, formula in words and numbers; missing closing stays нема даних. No buy verdict.",
  "parameters":{"type":"object","properties":{"company":{"type":"string"},"ticker":{"type":"string"},"event_type":{"type":"string"},"deal_price":{"type":"number"},"closing_date":{"type":"string"},"risk":{"type":"string"},"source":{"type":"string"}},"required":["company","ticker","event_type","deal_price","source"]}}},
 {"type":"function","function":{"name":"check_special_spreads",
  "description":"Weekly spread check for recorded special situations: re-reads «Особливі ситуації» tab, refreshes price, spread, annualized in place, reports each line. No buy verdict.",
  "parameters":{"type":"object","properties":{}}}},
 {"type":"function","function":{"name":"record_ncav_candidate",
  "description":"Insert a net-net candidate block into its country section of the main NCAV tab (Аркуш1), creating the section if needed. Only for companies that passed screening: price/NCAV computed from official figures, not loss-making. Amounts in millions, same currency as price. Always fill business (what it does / how it earns, plain words) and conclusion.",
  "parameters":{"type":"object","properties":{"company":{"type":"string"},"ticker":{"type":"string"},"price":{"type":"number"},"shares_m":{"type":"number"},"current_assets_m":{"type":"number"},"total_liabilities_m":{"type":"number"},"source":{"type":"string"},"price_date":{"type":"string","description":"date of the price, YYYY-MM-DD"},"note":{"type":"string"},"business":{"type":"string"},"conclusion":{"type":"string"}},"required":["company","ticker","price","shares_m","current_assets_m","total_liabilities_m","source","price_date","business","conclusion"]}}},
 {"type":"function","function":{"name":"record_company_case",
  "description":"Write a full company case block into the DCF tab (Оцінка — DCF) of the main Buffett sheet: price with date, wonderful block score, management, balance, revenue, OCF, capex, FCF as live formula =OCF-capex with formula in words, DCF assumptions, value, buy limit as live formula =value*0.7 (30% margin; Graham 2/3 is net-net only), verdict, sources. Only when Ruslana asks to record the case. Fill only verified numbers with sources and price_date; missing fields stay empty, never invent. An existing block for the ticker is never overwritten; the tool re-reads and verifies. The block itself carries abbreviation notes in column C; in your message expand abbreviations at first use too.",
  "parameters":{"type":"object","properties":{"company":{"type":"string"},"ticker":{"type":"string"},"price":{"type":"number"},"price_date":{"type":"string","description":"YYYY-MM-DD"},"currency":{"type":"string","description":"symbol, default $"},"wonderful_score":{"type":"number","description":"0-100"},"management":{"type":"string"},"current_assets_m":{"type":"number"},"total_liabilities_m":{"type":"number"},"shares_m":{"type":"number"},"revenue_m":{"type":"number"},"ocf_m":{"type":"number"},"capex_m":{"type":"number"},"growth_pct":{"type":"number"},"discount_pct":{"type":"number"},"terminal_pct":{"type":"number"},"dcf_assumptions":{"type":"string"},"dcf_value":{"type":"number"},"verdict":{"type":"string","description":"Купувати / Тримати / Продавати"},"conclusion":{"type":"string"},"sources":{"type":"string"}},"required":["company","ticker","price_date","sources"]}}},
 {"type":"function","function":{"name":"move_ncav_block",
  "description":"Move an existing net-net block on the main NCAV tab (Аркуш1) into its country section (e.g. ЯПОНІЯ for .T tickers) and fix its labels. Use when Ruslana says a block stands in the wrong place. One company per call; verify by the tool result, it re-reads the tab.",
  "parameters":{"type":"object","properties":{"company":{"type":"string"},"ticker":{"type":"string"}},"required":["company"]}}},
 {"type":"function","function":{"name":"read_own_code",
  "description":"Read your own source code file (e.g. core/chat_tools.py) to diagnose your tools. Read-only.",
  "parameters":{"type":"object","properties":{"path":{"type":"string"},"start_line":{"type":"integer"}},"required":["path"]}}},
 {"type":"function","function":{"name":"edit_sheet",
  "description":"Write values into a small explicit range of one of Ruslana's Google Sheets (e.g. move/repair blocks, fix cells, add journal columns). values is a list of rows, each a list of cells, shape exactly matching range_a1; formulas are refused. file is a NAME from the allowlist only ('головна' default, 'паперовий портфель' for the separate paper-portfolio file, or 'net-net' for the screening file «Net-net — ранній Баффет», where 'Відсів агента' lives -- fill screening gaps there, not in the main file); never pass a spreadsheet ID, other files are refused. Before writing it reads the WHOLE tab, after writing it re-reads the whole tab and verifies the full content: the edited range cell by cell and everything outside it unchanged; success is reported only then, with the whole tab shown with row numbers so a stale row outside the range is visible, not hidden.",
  "parameters":{"type":"object","properties":{"tab":{"type":"string"},"range_a1":{"type":"string"},"values":{"type":"array","items":{"type":"array","items":{"type":"string"}}},"file":{"type":"string","enum":["головна","паперовий портфель","net-net"]}},"required":["tab","range_a1","values"]}}},
 {"type":"function","function":{"name":"create_sheet_tab",
  "description":"Create one new tab in one of Ruslana's Google Sheets when the tab a task needs does not exist yet (edit_sheet/read_screening_sheet answer Sheets API 400 for a missing tab). file is a NAME from the allowlist only ('головна' default, 'паперовий портфель', 'net-net'); never pass a spreadsheet ID. Idempotent: an existing tab is reported as already there, nothing written. Creation is verified by re-reading the tab list; then fill the tab with edit_sheet and show the read-back. Never ask Ruslana to create a tab by hand.",
  "parameters":{"type":"object","properties":{"tab":{"type":"string"},"file":{"type":"string","enum":["головна","паперовий портфель","net-net"]}},"required":["tab"]}}},
 {"type":"function","function":{"name":"run_in_sandbox",
  "description":"Run Python code in an isolated E2B sandbox (fresh machine per call, 60s limit, no internet) and get stdout/stderr/result/error back. Use to reproduce an error, test a fix, or check a calculation before claiming it works - pass test/fake data inside the code. The sandbox has NO access to API keys, the Google Sheet or Telegram, and nothing you run there changes the main code: a patch to the main code is only with Ruslana's word, after you show her the change and the sandbox test result.",
  "parameters":{"type":"object","properties":{"code":{"type":"string","description":"self-contained Python code, print() what you want to see"},"timeout_seconds":{"type":"integer","description":"optional, max 60"}},"required":["code"]}}},
 {"type":"function","function":{"name":"earnings_calendar",
  "description":"Next earnings/report dates for a BATCH of tickers (max 15 per call, call again for the rest) from primary sources only: company IR page, exchange (TSE/JPX for .T), SEC EDGAR / EDINET. Every date carries its source URL. A date is official only when read on a primary source; aggregator calendars (Zacks, MarketBeat, Kabutan) are reported as a labelled estimate, never as the date. When no official date is announced the tool says so explicitly. Results cached 7 days per ticker. Use for «Розклад звітів» and report-date questions instead of guessing windows; write only what it returns: official date + source, or «офіційної нема» + labelled estimate.",
  "parameters":{"type":"object","properties":{"tickers":{"type":"array","items":{"type":"string"},"description":"tickers, e.g. ['2193.T','COIN','MOMO']"},"companies":{"type":"string","description":"optional comma-separated company names parallel to tickers"}},"required":["tickers"]}}},
 {"type":"function","function":{"name":"edgar_filings",
  "description":"Recent SEC EDGAR filings for a US ticker from the primary source (no key): date, form (10-K/10-Q/8-K/4/13F...), period, accession number and direct link to the filing document. Optional forms filter comma-separated, e.g. '8-K,10-Q'. Use to verify a figure or event in the filing itself and to put a primary-source link beside every key figure. Unknown ticker is an explicit error, never guess a CIK.",
  "parameters":{"type":"object","properties":{"symbol":{"type":"string"},"forms":{"type":"string"},"limit":{"type":"integer"}},"required":["symbol"]}}},
 {"type":"function","function":{"name":"edgar_insider",
  "description":"Latest insider transactions (Form 4) for a US ticker parsed from SEC EDGAR ownership XML: owner, date, transaction code in words, shares, price, amount formula, filing link. Only open-market purchases (code P), especially a cluster of several insiders, are a buying signal; grants, option exercises and tax withholding are named as such and are not signals. Context for finalists and event cases, never a buy verdict alone.",
  "parameters":{"type":"object","properties":{"symbol":{"type":"string"},"limit":{"type":"integer"}},"required":["symbol"]}}},
 {"type":"function","function":{"name":"edgar_search",
  "description":"SEC EDGAR full-text search over recent filings (primary source, no key): exact phrase, optional forms filter (e.g. '8-K'), days back. Returns filing date, form, company and direct link. Candidates unverified: read the filing itself before any conclusion. Use to find dated catalysts and forced-flow events early, before price moves. No buy verdict.",
  "parameters":{"type":"object","properties":{"query":{"type":"string"},"forms":{"type":"string"},"days":{"type":"integer"},"limit":{"type":"integer"}},"required":["query"]}}},
 {"type":"function","function":{"name":"fred_macro",
  "description":"Official macro data from FRED (Federal Reserve Bank of St. Louis, primary source). No series argument: curated snapshot (10y/2y yields, yield curve, high-yield spread, unemployment, CPI, fed funds, VIX, financial conditions, jobless claims) with dates, changes and links. With series: one series by FRED code (DGS10, UNRATE...) or alias (10y, curve, hy_spread, unemployment, cpi, vix...), latest value, previous, change formula. Thermometer for cycle phase and entry timing, never company choice. Needs FRED_API_KEY in the environment; without it the tool says so and returns no numbers -- never invent macro figures.",
  "parameters":{"type":"object","properties":{"series":{"type":"string"},"limit":{"type":"integer"}}}}},
 {"type":"function","function":{"name":"add_correction",
  "description":"Save a correction/rule Ruslana gives about how you should work, into the corrections journal.",
  "parameters":{"type":"object","properties":{"rule":{"type":"string"}},"required":["rule"]}}},
]

# Single registry of every tool that writes (sheet, memory, notes,
# skills, corrections). The runner's false-claim guard reads THIS set:
# a new write tool added to TOOLS must be added here too, or a true
# "записано" after it is rejected as invented (21 Dec 2026:
# record_special_situation wrote the SPWH row, guard said it had not;
# record_company_case and check_special_spreads were missing too).
# tests/test_runner.py fails if a write-looking tool is absent here.
WRITE_TOOLS = {"record_screening_result", "record_ncav_candidate",
               "record_company_case", "record_special_situation",
               "check_special_spreads", "edit_sheet", "move_ncav_block",
               "create_sheet_tab", "delete_memory", "write_note", "write_skill",
               "add_correction"}

def _run(name: str, args: dict) -> str:
    result = _run_inner(name, args)
    from core.tool_log import log_tool
    log_tool(name, args, result)
    return result


def _run_inner(name: str, args: dict) -> str:
    try:
        if name == "check_prices":
            from core.prices import check_all
            rows = check_all()
            below = [r for r in rows if r.get("below_buy")]
            lines = [f"{r['name']} ({r['symbol']}): {r['last_price']} {r.get('currency','')}, "
                     f"межа {r['buy_price']}, нижче на {abs(r['distance_percent']):.1f}%"
                     for r in below]
            return ("Нижче межі купівлі:\n" + "\n".join(lines)) if lines else \
                   "Жодна компанія зараз не нижче межі купівлі."
        if name == "record_screening_result":
            from core.sheet_results import append_rows
            row = [date.today().isoformat(), str(args.get("company","")),
                   str(args.get("ticker","")), str(args.get("price","нема даних")),
                   str(args.get("pe","нема даних")), str(args.get("loss_years","нема даних")),
                   str(args.get("verdict","")), str(args.get("trouble","")),
                   str(args.get("source",""))]
            from core.sheet_results import read_rows
            ok_b, before = read_rows()
            n_before = len(before.splitlines()) if ok_b else None
            ok, msg = append_rows([row])
            if not ok:
                return f"Запис не вдався: {msg}"
            ok_a, after = read_rows()
            n_after = len(after.splitlines()) if ok_a else None
            if n_before is not None and n_after is not None:
                if n_after > n_before:
                    return (f"Записано і перевірено перечитуванням: рядків було "
                            f"{n_before}, стало {n_after}. {row[1]} — {row[6]}.")
                return (f"Запис НЕ підтвердився: рядків було {n_before}, "
                        f"лишилося {n_after}. Скажи Руслані чесно.")
            return f"Записано у вкладку «Відсів агента»: {row[1]} — {row[6]} (перевірити перечитуванням не вдалося)."
        if name == "web_search":
            from core.search import search_web
            out = search_web(str(args.get("query","")),
                             max_results=args.get("max_results") or 5,
                             include_domains=args.get("include_domains"),
                             exclude_domains=args.get("exclude_domains"),
                             topic=str(args.get("topic","")),
                             time_range=str(args.get("time_range","")),
                             search_depth=str(args.get("search_depth","")),
                             strict_query=True)
            return out or "Пошук нічого не дав. Переформулюй запит або зміни домени."
        if name == "fetch_url":
            from core.research_fetch import fetch_url
            return fetch_url(str(args.get("url","")),
                             max_chars=args.get("max_chars") or 12000)
        if name == "edgar_read":
            from core.edgar_fred import edgar_read
            return edgar_read(str(args.get("url","")),
                              phrase=str(args.get("phrase","")))
        if name == "company_financials":
            from core.financials import company_financials
            return company_financials(str(args.get("symbol", "")))
        if name == "europe_financials":
            from core.europe_financials import europe_financials
            return europe_financials(str(args.get("query", "")))
        if name == "price_history":
            from core.price_history import price_history
            return price_history(str(args.get("symbol", "")))
        if name == "cftc_positioning":
            from core.cftc_cot import cftc_positioning
            return cftc_positioning(str(args.get("market", "sp500")))
        if name == "list_memory":
            from core.db import get_core_memory
            rows = get_core_memory()
            if not rows:
                return "Пам'ять порожня."
            from collections import defaultdict
            g = defaultdict(list)
            for r in rows:
                g[r["namespace"]].append(f"- {r['key']}: {str(r['value'])[:160]}")
            return "\n\n".join(f"[{ns}] {len(v)}\n" + "\n".join(v[:30])
                                 for ns, v in sorted(g.items()))
        if name == "write_note":
            from core.db import upsert_memory_with_embedding
            upsert_memory_with_embedding("notes", str(args["key"])[:80],
                str(args["value"])[:2000], "agent_note", 1.0)
            return f"Нотатку «{args['key']}» записано."
        if name == "read_notes":
            from core.db import get_core_memory
            rows = get_core_memory("notes")
            if not rows:
                return "Нотаток ще нема."
            return "\n\n".join(f"## {r['key']}\n{r['value']}" for r in rows)
        if name == "delete_memory":
            from core.memory import delete_core_memory
            from core.db import get_core_memory
            ns = str(args["namespace"]).strip()
            # Guardrail (15 Dec 2026): the corrections journal, facts about
            # Ruslana, the agent's notes and its self-written skills are
            # never deletable by the model, even if it misreads a cleanup
            # request. Those are removed only by Ruslana herself (Supabase
            # panel) or by Olive at her word.
            if ns in {"corrections", "notes", "skills"}:
                return (f"Полиця {ns} захищена: її не можна видаляти цим "
                        "інструментом. Нічого не видалено.")
            if ns == "user" and not args.get("key"):
                return ("Полицю user цілком видаляти не можна. "
                        "Один точний ключ — можна, вкажи key.")
            if not ns:
                return "Не вказано полицю. Нічого не видалено."
            rows = get_core_memory(ns)
            if args.get("key"):
                rows = [r for r in rows if r["key"] == args["key"]]
            n = sum(1 for r in rows if delete_core_memory(ns, r["key"]))
            return f"Видалено записів: {n} з полиці {ns}."
        if name == "read_screening_sheet":
            from core.sheet_results import read_rows
            ok, text = read_rows(file=args.get("file"),
                                 tab=args.get("tab"))
            return text if ok else f"Не вдалося прочитати таблицю: {text}"
        if name == "write_skill":
            from core.db import upsert_memory_with_embedding
            upsert_memory_with_embedding("skills", str(args["key"])[:80],
                str(args["value"])[:4000], "agent_skill", 1.0)
            return f"Скіл «{args['key']}» записано."
        if name == "read_skill":
            from core.db import get_core_memory
            for r in get_core_memory("skills"):
                if r["key"] == args["key"]:
                    return r["value"]
            return "Такого скіла ще нема."
        if name == "screen_companies":
            import os, requests
            key = os.getenv("EDINETDB_API_KEY", "")
            if not key:
                return "Нема ключа EDINETDB_API_KEY."
            ratio = float(args.get("min_ratio") or 1.0)
            r = requests.get("https://edinetdb.jp/v1/screener",
                params={"net_cash_ratio_gte": ratio, "sort": "net_cash_ratio",
                        "order": "desc", "limit": 30},
                headers={"X-API-Key": key}, timeout=30)
            if r.status_code != 200:
                return f"Скринер відповів {r.status_code}: {r.text[:200]}"
            data = r.json()
            items = []
            if isinstance(data, list):
                items = data
            elif isinstance(data, dict):
                for k in ("data", "companies", "results", "items"):
                    v = data.get(k)
                    if isinstance(v, list):
                        items = v; break
                    if isinstance(v, dict):
                        for kk in ("data", "companies", "results", "items"):
                            if isinstance(v.get(kk), list):
                                items = v[kk]; break
            items = [it for it in items if isinstance(it, dict)]
            if not items:
                return f"Скринер нікого не знайшов (відповідь: {str(data)[:300]})."
            lines = []
            for it in items[:30]:
                picked = {k: it.get(k) for k in
                    ("name","company_name","code","ticker","net_cash_ratio","market_cap") if it.get(k) is not None}
                lines.append(str(picked) if picked else str(it)[:400])
            return "\n".join(lines)
        if name == "screen_us_companies":
            from core.us_netnet import screen_us_netnet
            return screen_us_netnet(limit=int(args.get("limit") or 25))
        if name == "screen_taiwan_companies":
            from core.taiwan_netnet import screen_taiwan_netnet
            return screen_taiwan_netnet(limit=int(args.get("limit") or 25))
        if name == "screen_special_situations":
            from core.special_situations import screen_special_situations
            return screen_special_situations(days=int(args.get("days") or 7), limit=int(args.get("limit") or 15))
        if name == "screen_events":
            from core.event_monitor import weekly_scan
            return weekly_scan(force=True) or "Монітор подій: нових великих кандидатів нема."
        if name == "scan_event_calendar":
            from core.advanced_events import weekly_advanced_scan
            return weekly_advanced_scan(force=True) or "Розширений монітор подій: нових кандидатів нема."
        if name == "record_special_situation":
            from core.special_situations import record_special_situation
            ok, msg = record_special_situation(args)
            return msg if ok else f"Запис не вдався: {msg}"
        if name == "check_special_spreads":
            from core.special_situations import check_special_spreads
            return check_special_spreads()
        if name == "record_ncav_candidate":
            # Guard (case 8): a number without source or price date
            # never reaches the sheet.
            if not str(args.get("source", "")).strip():
                return ("Не записую: нема джерела цифр. Вкажи джерело "
                        "(наприклад EDINET DB або SEC EDGAR) і повтори.")
            if not str(args.get("price_date", "")).strip():
                return ("Не записую: нема дати ціни. Вкажи price_date "
                        "(YYYY-MM-DD) і повтори.")
            from core.sheet_results import append_ncav_block
            ok, msg = append_ncav_block(args["company"], args["ticker"], args["price"],
                args["shares_m"], args["current_assets_m"], args["total_liabilities_m"],
                args["source"], args.get("note",""),
                args.get("business",""), args.get("conclusion",""),
                price_date=str(args["price_date"]).strip())
            return f"Записано в основну net-net вкладку: {msg}" if ok else f"Запис не вдався: {msg}"
        if name == "record_company_case":
            if not str(args.get("sources", "")).strip():
                return "Не записую кейс: нема джерел цифр."
            if not str(args.get("price_date", "")).strip():
                return "Не записую кейс: нема дати ціни (price_date)."
            from core.company_case import record_company_case
            ok, msg = record_company_case(args)
            return msg if ok else f"Запис кейсу не вдався: {msg}"
        if name == "move_ncav_block":
            from core.sheet_results import move_ncav_block
            ok, msg = move_ncav_block(args["company"], args.get("ticker",""))
            return msg if ok else f"Пересування не вдалося: {msg}"
        if name == "read_own_code":
            import os
            path = str(args["path"]).lstrip("/")
            if ".." in path or not path.endswith((".py",".md")):
                return "Можна читати тільки .py і .md файли свого коду."
            full = os.path.join(os.getcwd(), path)
            if not os.path.isfile(full):
                return f"Файлу {path} нема."
            with open(full, encoding="utf-8", errors="ignore") as f:
                lines = f.read().splitlines()
            start = max(1, int(args.get("start_line") or 1))
            chunk = lines[start-1:start+299]
            out = "\n".join(f"{start+i}: {l}" for i, l in enumerate(chunk))
            if start + len(chunk) - 1 < len(lines):
                out += f"\n... файл має {len(lines)} рядків, далі читай start_line={start+len(chunk)}"
            return out
        if name == "edit_sheet":
            from core.sheet_results import edit_sheet
            ok, msg = edit_sheet(str(args["tab"]), str(args["range_a1"]),
                                 args["values"], file=args.get("file"))
            return msg if ok else f"Редагування не вдалося: {msg}"
        if name == "create_sheet_tab":
            from core.sheet_results import create_sheet_tab
            ok, msg = create_sheet_tab(str(args["tab"]),
                                       file=args.get("file"))
            return msg if ok else f"Створення вкладки не вдалося: {msg}"
        if name == "run_in_sandbox":
            from core.sandbox import run_in_sandbox
            return run_in_sandbox(str(args.get("code", "")),
                                  args.get("timeout_seconds"))
        if name == "earnings_calendar":
            from core.earnings_calendar import earnings_calendar
            return earnings_calendar(args.get("tickers") or [],
                                     companies=str(args.get("companies", "")))
        if name == "edgar_filings":
            from core.edgar_fred import edgar_filings
            return edgar_filings(str(args.get("symbol", "")),
                                 forms=str(args.get("forms", "")),
                                 limit=int(args.get("limit") or 10))
        if name == "edgar_insider":
            from core.edgar_fred import edgar_insider
            return edgar_insider(str(args.get("symbol", "")),
                                 limit=int(args.get("limit") or 10))
        if name == "edgar_search":
            from core.edgar_fred import edgar_search
            return edgar_search(str(args.get("query", "")),
                                forms=str(args.get("forms", "")),
                                days=int(args.get("days") or 30),
                                limit=int(args.get("limit") or 10))
        if name == "fred_macro":
            from core.edgar_fred import fred_series, fred_snapshot
            series = str(args.get("series", "")).strip()
            if series:
                return fred_series(series,
                                   limit=int(args.get("limit") or 5))
            return fred_snapshot()
        if name == "add_correction":
            from core.corrections import handle_correction_command
            r = handle_correction_command("поправка: " + str(args.get("rule","")))
            return r["answer"] if r else "Не вдалося записати поправку."
        return f"Невідомий інструмент: {name}"
    except Exception as e:
        logger.exception("chat tool %s failed", name)
        return f"Інструмент {name} не спрацював: {e}"

def _extra_body(model: str) -> dict:
    # GLM-5.3-Flash always reasons and defaults to maximum effort, which
    # makes ordinary chat slow. Low effort is the speed setting Ruslana
    # asked for; other models keep their own defaults.
    if "glm-5.3" in model.lower():
        return {"reasoning": {"effort": "low"}}
    return {}


import re as _re
_TEXT_CALL_RE = _re.compile(r"<tool_call>\s*([a-z_]+)\s*(.*?)</tool_call>", _re.DOTALL)
_OLD_CALL_RE = _re.compile(r"<toolcall>\s*(\{.*?\})\s*</toolcall>", _re.DOTALL)
_ARG_RE = _re.compile(r"<arg_key>(.*?)</arg_key>\s*<arg_value>(.*?)</arg_value>", _re.DOTALL)

def execute_text_tool_calls_detailed(content: str):
    """Execute printed tool calls for real, strip markup.

    Handles both printed formats: <tool_call>name<arg_key>.. and the old
    <toolcall>{"tool": .., "input": {..}}</toolcall>. Invented tool
    names are stripped, never executed. Returns
    (clean_text, [(name, args, result), ...])."""
    executed = []
    known = {t["function"]["name"] for t in TOOLS}
    def _sub_new(m):
        name, body = m.group(1), m.group(2)
        args = {k.strip(): v.strip() for k, v in _ARG_RE.findall(body)}
        if name in known:
            executed.append((name, args, _run(name, args)))
        return ""
    def _sub_old(m):
        try:
            parsed = json.loads(m.group(1))
            name = parsed.get("tool", "")
            args = parsed.get("input", {}) or {}
        except Exception:
            return ""
        if name in known:
            executed.append((name, args, _run(name, args)))
        return ""
    clean = _TEXT_CALL_RE.sub(_sub_new, content or "")
    clean = _OLD_CALL_RE.sub(_sub_old, clean).strip()
    return clean, executed

def execute_text_tool_calls(content: str):
    """Backward-compatible wrapper: (clean_text, executed_names)."""
    clean, executed = execute_text_tool_calls_detailed(content)
    return clean, [name for name, _, _ in executed]

def _require_answer(text: str) -> str:
    """An empty model reply is a failure, not an answer. Raising here
    makes route_llm fall back to the next model instead of sending
    Ruslana an empty message (seen 16 Dec: a literal EMPTY row)."""
    clean = (text or "").strip()
    if not clean or clean.upper() == "EMPTY":
        raise ValueError("model returned an empty answer")
    return clean

def call_with_tools(messages, model: str) -> str:
    """OpenRouter chat with tool-calling loop (max 4 tool rounds)."""
    from openai import OpenAI
    from core.config import OPENROUTER_API_KEY
    client = OpenAI(base_url="https://openrouter.ai/api/v1",
                    api_key=OPENROUTER_API_KEY, timeout=90)
    msgs = list(messages)
    for _ in range(4):
        resp = client.chat.completions.create(
            model=model, messages=msgs, tools=TOOLS,
            extra_body=_extra_body(model))
        msg = resp.choices[0].message
        if not msg.tool_calls:
            clean, executed = execute_text_tool_calls(msg.content or "")
            if executed:
                msgs.append({"role": "assistant", "content": clean or "Виконую."})
                msgs.append({"role": "user", "content":
                    f"Система виконала твої текстові виклики: {', '.join(executed)}. "
                    "Тепер дай фінальну відповідь простою мовою, тільки за фактом виконаного."})
                continue
            return _require_answer(clean)
        msgs.append(msg.model_dump(exclude_none=True))
        for tc in msg.tool_calls:
            try: args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError: args = {}
            msgs.append({"role":"tool","tool_call_id":tc.id,
                         "content":_run(tc.function.name, args)})
    resp = client.chat.completions.create(
        model=model, messages=msgs, extra_body=_extra_body(model))
    return _require_answer(resp.choices[0].message.content or "")
