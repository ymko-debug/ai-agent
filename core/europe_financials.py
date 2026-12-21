"""European company financials from ESEF annual reports.

Source: filings.xbrl.org (XBRL International filing index), public JSON
API, no key. Annual reports only, repository incomplete, Germany absent.
Lookup is by company name or LEI, never by ticker. The filing's
xBRL-JSON facts carry IFRS concepts; a concept the company did not tag
stays explicitly missing, never zero and never invented.
"""
from __future__ import annotations
import json, re, requests
from datetime import date, timedelta

BASE = "https://filings.xbrl.org"
HEADERS = {"User-Agent": "personal-research-agent (ESEF annual reports)",
           "Accept": "application/vnd.api+json"}
LEI_RE = re.compile(r"^[A-Z0-9]{18}[0-9]{2}$")

CAPEX_CONCEPTS = [
    "ifrs-full:PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",
    "ifrs-full:PurchaseOfIntangibleAssetsClassifiedAsInvestingActivities",
    "ifrs-full:PurchaseOfPropertyPlantAndEquipment",
]


def _get(url, params=None, timeout=60, accept=None):
    # The static xBRL-JSON file rejects the JSON:API Accept header (406,
    # live LVMH test 20 Dec 2026); only /api/ calls carry it.
    headers = {**HEADERS, "Accept": accept} if accept else HEADERS
    r = requests.get(url, params=params, headers=headers, timeout=timeout)
    r.raise_for_status()
    return r.json()


def _find_entity(query: str):
    """Return (entity dict, error text). Name search never guesses among
    several matches: it lists them and asks for the LEI."""
    q = query.strip()
    if LEI_RE.match(q.upper()):
        return {"identifier": q.upper(), "name": None}, None
    f = json.dumps([{"name": "name", "op": "ilike", "val": f"%{q}%"}])
    data = _get(f"{BASE}/api/entities",
                {"filter": f, "page[size]": 20}).get("data", [])
    if not data:
        return None, (f"filings.xbrl.org не знайшов компанію «{q}». "
                      "Репозиторій неповний, Німеччини в ньому нема; "
                      "спробуй точну назву або LEI.")
    exact = [d for d in data
             if d["attributes"]["name"].strip().lower() == q.lower()]
    if len(exact) == 1:
        data = exact
    if len(data) > 1:
        lines = "\n".join(
            f"- {d['attributes']['name']} (LEI {d['attributes']['identifier']})"
            for d in data[:10])
        return None, ("Знайшлося кілька компаній, не вгадую. "
                      f"Уточни назву або дай LEI:\n{lines}")
    a = data[0]["attributes"]
    return {"identifier": a["identifier"], "name": a["name"]}, None


def _latest_filing(lei: str):
    data = _get(f"{BASE}/api/entities/{lei}/filings",
                {"sort": "-period_end", "page[size]": 20}).get("data", [])
    for d in data:
        if d["attributes"].get("json_url"):
            return d["attributes"]
    return None


def _facts(doc: dict):
    """Undimensioned numeric facts only: a segment breakdown is not the
    company total."""
    out = []
    for f in (doc.get("facts") or {}).values():
        dims = f.get("dimensions") or {}
        if set(dims) - {"concept", "period", "unit", "entity"}:
            continue
        try:
            # xBRL-JSON carries values as strings ("84683000000.0").
            value = float(f["value"])
        except (KeyError, TypeError, ValueError):
            continue
        out.append((dims.get("concept", ""),
                    int(value) if value.is_integer() else value,
                    dims.get("period", ""), dims.get("unit", "")))
    return out


def _instant(facts, concepts, period_end: str):
    """Latest balance fact at or just after period end (ESEF instants are
    often dated the next day, e.g. 2025-01-01 for 2024-12-31)."""
    limit = (date.fromisoformat(period_end) + timedelta(days=2)).isoformat()
    best = None
    for concept in concepts:
        for c, v, period, unit in facts:
            if c == concept and "/" not in period and period[:10] <= limit:
                if best is None or period > best[2]:
                    best = (v, unit, period[:10])
        if best:
            break
    return best


def _duration(facts, concepts):
    """Full-year flow fact: duration over 300 days, latest end."""
    best = None
    for concept in concepts:
        for c, v, period, unit in facts:
            if c != concept or "/" not in period:
                continue
            start, end = period.split("/", 1)
            try:
                days = (date.fromisoformat(end[:10])
                        - date.fromisoformat(start[:10])).days
            except ValueError:
                continue
            if days > 300 and (best is None or end > best[3]):
                best = (v, unit, start[:10], end[:10])
        if best:
            break
    return best


def _ccy(unit: str):
    return unit.split(":")[-1] if unit.startswith("iso4217:") else unit


def europe_financials(query: str) -> str:
    try:
        entity, err = _find_entity(query)
        if err:
            return err
        filing = _latest_filing(entity["identifier"])
        if not filing:
            return (f"У filings.xbrl.org нема річного звіту з даними для "
                    f"{entity['name'] or entity['identifier']}.")
        doc = _get(BASE + filing["json_url"], timeout=90,
                   accept="application/json")
    except Exception as e:
        return f"Не вдалося отримати ESEF звіт «{query}»: {e}"
    facts = _facts(doc)
    period_end = filing["period_end"]
    ca = _instant(facts, ["ifrs-full:CurrentAssets"], period_end)
    tl = _instant(facts, ["ifrs-full:Liabilities"], period_end)
    tl_note = ""
    if not tl:
        cur = _instant(facts, ["ifrs-full:CurrentLiabilities"], period_end)
        non = _instant(facts, ["ifrs-full:NoncurrentLiabilities"], period_end)
        if cur and non:
            tl = (cur[0] + non[0], cur[1], cur[2])
            tl_note = (f" (усі зобов'язання = поточні + непоточні = "
                       f"{cur[0]} + {non[0]} = {tl[0]})")
        else:
            # Same universal fallback as SEC: assets - equity, same
            # period end (facts here are already pinned to it).
            assets = _instant(facts, ["ifrs-full:Assets"], period_end)
            equity = _instant(facts, ["ifrs-full:Equity"], period_end)
            if assets and equity:
                tl = (assets[0] - equity[0], assets[1], assets[2])
                tl_note = (f" (усі зобов'язання = усі активи - власний "
                           f"капітал = {assets[0]} - {equity[0]} = "
                           f"{tl[0]}, тег Liabilities відсутній)")
    sh = _instant(facts, ["ifrs-full:NumberOfSharesOutstanding"], period_end)
    rev = _duration(facts, ["ifrs-full:Revenue",
                            "ifrs-full:RevenueFromContractsWithCustomers"])
    ni = _duration(facts, ["ifrs-full:ProfitLoss"])
    ocf = _duration(facts, ["ifrs-full:CashFlowsFromUsedInOperatingActivities"])
    capex_parts = [_duration(facts, [c]) for c in CAPEX_CONCEPTS]
    capex_parts = [p for p in capex_parts if p]
    # PPE + intangibles are separate tags; summing both is the capex.
    capex = None
    if capex_parts:
        capex = (sum(abs(p[0]) for p in capex_parts), capex_parts[0][1],
                 capex_parts[0][2], capex_parts[0][3])
    ccy = _ccy((ca or rev or ocf or (None, ""))[1])
    name = entity["name"] or entity["identifier"]
    lines = [f"{name} (LEI {entity['identifier']}, країна "
             f"{filing.get('country')}): річний звіт ESEF, період до "
             f"{period_end}, опубліковано {filing.get('published') or 'дата не вказана'}"]
    try:
        age = (date.today() - date.fromisoformat(period_end)).days
        if age > 550:
            lines.append(f"УВАГА: звіт старий, період до {period_end}, йому "
                         f"{age} днів. Репозиторій може відставати; скажи "
                         "про це Руслані, свіжіший звіт шукай окремо.")
    except ValueError:
        pass
    lines.append(
        f"Баланс на {period_end}, валюта {ccy}: оборотні активи "
        f"{ca[0] if ca else 'нема даних'}, усі зобов'язання "
        f"{tl[0] if tl else 'нема даних'}{tl_note}, акцій в обігу "
        f"{sh[0] if sh else 'нема даних (середньозважені акції для NCAV не беру)'}")
    flow = ocf or rev
    # XBRL duration end is exclusive (2025-01-01 means through 2024-12-31).
    flow_end = ((date.fromisoformat(flow[3]) - timedelta(days=1)).isoformat()
                if flow else None)
    lines.append(
        f"Виручка {rev[0] if rev else 'нема даних'}, чистий прибуток "
        f"{ni[0] if ni else 'нема даних'}, період потоків "
        f"{flow[2] + '..' + flow_end if flow else 'нема даних'}")
    if ocf and capex:
        lines.append(
            f"Грошовий потік: операційний (OCF) {ocf[0]}, капітальні "
            f"витрати (capex) {capex[0]}, вільний потік FCF = OCF - capex "
            f"= {ocf[0]} - {capex[0]} = {ocf[0] - capex[0]} {ccy}")
    else:
        missing = "OCF" if not ocf else "capex"
        lines.append(
            f"Грошовий потік: операційний (OCF) "
            f"{ocf[0] if ocf else 'нема даних'}, капітальні витрати "
            f"(capex) {capex[0] if capex else 'нема даних'}; {missing} у "
            "звіті не тегований, FCF не рахую, не вигадуй.")
    if ca and tl and sh:
        ncav = (ca[0] - tl[0]) / sh[0]
        lines.append(f"NCAV на акцію = ({ca[0]} - {tl[0]}) / {sh[0]} = "
                     f"{ncav:.2f} {ccy} (ціни тут нема, ціна/NCAV рахуй "
                     "з ціною тієї ж валюти і датою)")
    lines.append("Джерело: filings.xbrl.org, ESEF річний звіт, xBRL-JSON; "
                 "тільки річні звіти, Німеччини в репозиторії нема.")
    from core.abbreviations import append_notes
    return append_notes("\n".join(lines))
