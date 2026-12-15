"""Price watch chat commands: add/remove/list/check watched companies.

input_data: {"action": "add"|"remove"|"list"|"check",
             "name": "Lululemon", "symbol": "LULU", "market": "US"|"PL"|"JP",
             "buy_price": 131.89 (optional)}
Ticker format: US as-is (LULU), Poland with .WA (ALR.WA), Japan with .T (2193.T).
"""
from core import prices


def _describe(entry: dict) -> dict:
    status = prices.status_for(entry)
    return {
        "name": entry.get("name"),
        "symbol": entry.get("symbol"),
        "market": prices.MARKETS.get(entry.get("market", ""), entry.get("market")),
        "buy_price": entry.get("buy_price"),
        "last_price": entry.get("last_price"),
        "currency": entry.get("currency"),
        "below_buy": status.get("below_buy"),
        "distance_percent": status.get("distance_percent"),
        "last_checked": entry.get("last_checked"),
    }


def run(input_data: dict) -> dict:
    action = (input_data.get("action") or "list").lower()

    if action == "add":
        # Accept the field names models naturally produce, not only ours.
        name = (input_data.get("name") or input_data.get("company_name")
                or input_data.get("company") or "").strip()
        symbol = (input_data.get("symbol") or input_data.get("ticker")
                  or "").strip().upper()
        if not name:
            name = symbol
        market = (input_data.get("market") or "US").upper()
        market = {"США": "US", "USA": "US", "ПОЛЬЩА": "PL", "POLAND": "PL",
                  "ЯПОНІЯ": "JP", "JAPAN": "JP"}.get(market, market)
        buy_price = input_data.get("buy_price")
        if buy_price is None:
            buy_price = input_data.get("purchase_price")
        if buy_price is None:
            buy_price = input_data.get("target_price")
        if buy_price is None:
            buy_price = input_data.get("price")
        if not name or not symbol:
            return {"status": "failed",
                    "error": "Потрібні назва компанії і тікер."}
        if market not in prices.MARKETS:
            return {"status": "failed",
                    "error": "Ринок має бути US, PL або JP."}
        try:
            target = float(buy_price) if buy_price not in (None, "") else None
        except (TypeError, ValueError):
            return {"status": "failed", "error": "Ціна купівлі не число."}
        prices.add_entry(name, symbol, market, buy_price=target)
        entries = prices.check_all()
        entry = next((e for e in entries if e["symbol"] == symbol), None)
        if entry is None or entry.get("last_price") is None:
            return {"status": "added_no_price",
                    "message": f"Додано {name} ({symbol}), але ціну зараз "
                               f"отримати не вдалося. Перевір тікер."}
        return {"status": "added", "entry": _describe(entry)}

    if action == "remove":
        symbol = (input_data.get("symbol") or input_data.get("ticker")
                  or "").strip().upper()
        if not symbol:
            return {"status": "failed", "error": "Потрібен тікер."}
        removed = prices.remove_entry(symbol)
        return {"status": "removed" if removed else "not_found",
                "symbol": symbol}

    if action == "check":
        entries = prices.check_all()
        return {"status": "checked",
                "thresholds": prices.thresholds_status(),
                "entries": [_describe(e) for e in entries]}

    entries = prices.load_watchlist()
    return {"status": "listed",
            "thresholds": prices.thresholds_status(),
            "entries": [_describe(e) for e in entries]}
