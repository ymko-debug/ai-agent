"""Sheet-threshold parser tests — fixture mirrors the real sheet layout
(values read 15.12.2026), no live calls."""
import json

from core import prices, sheet_thresholds as st

DCF_ROWS = [
    ["Nvidia (NVDA) — оцінка DCF: owner earnings проти ціни акції"],
    ["Дата ціни", "08.12.2026"],
    ["Ціна акції, $", "$129,86"],
    ["Сигнал: Купувати / Тримати / Продавати", "Тримати", "Продавати"],
    ["Ціна купівлі (запас 30% від вартості)", "99,79", "54,78"],
    [],
    ["Taiwan Semiconductor (TSMC, TSM) — оцінка DCF: owner earnings проти ціни розписки ADR"],
    ["Дата ціни", "11.12.2026"],
    ["Ціна акції, $", "$330,97"],
    ["Сигнал: Купувати / Тримати / Продавати", "Тримати", "Продавати"],
    ["Ціна купівлі (запас 30% від вартості)", "306,80", "187,09"],
    [],
    ["LVMH (MC.PA) — оцінка DCF: owner earnings проти ціни акції"],
    ["Ціна акції, €", "388,00"],
    ["Сигнал: Купувати / Тримати / Продавати", "Тримати", "Продавати"],
    ["Ціна купівлі (запас 30% від вартості)", "274,28", "202,14"],
    [],
    ["Rockwool A/S (ROCK-B.CO) — оцінка DCF: owner earnings проти ціни акції"],
    ["Ціна акції, DKK", "174,00"],
    ["Сигнал: Купувати / Тримати / Продавати", "Тримати", "Продавати"],
    ["Ціна купівлі (запас 30% від вартості)", "147,84", "116,54"],
    [],
    ["Novo Nordisk (NVO) — оцінка DCF: owner earnings проти ціни ADR"],
    ["Ціна ADR, $", "40,67"],
    ["Сигнал: Купувати / Тримати / Продавати", "Тримати", "Продавати"],
    ["Ціна купівлі (запас 30% від вартості)", "39,61", "28,00"],
    [],
    ["AstraZeneca (AZN) — оцінка DCF: owner earnings проти ціни акції (ВИНЯТОК із правила фільтра, рішення Ruslana 15.12.2026)"],
    ["Ціна акції, $", "184,69"],
    ["Сигнал: Купувати / Тримати / Продавати", "Продавати", "Продавати"],
    ["Ціна купівлі (запас 30% від вартості)", "86,52", "56,34"],
    [],
    ["NXP Semiconductors (NXPI) — оцінка DCF: owner earnings проти ціни акції (ВИНЯТОК із правила фільтра, рішення Ruslana 15.12.2026)"],
    ["Ціна акції, $", "240,55"],
    ["Сигнал: Купувати / Тримати / Продавати", "Продавати", "Продавати"],
    ["Ціна купівлі (запас 30% від вартості)", "124,84", "87,55"],
    [],
    ["Accenture (ACN) — оцінка DCF: owner earnings проти ціни акції"],
    ["Ціна акції, $", "233,94"],
    ["Сигнал: Купувати / Тримати / Продавати", "Тримати", "Продавати"],
    ["Ціна купівлі (запас 30% від вартості)", "190,43", "142,82"],
]

NCAV_ROWS = [
    ["США"],
    ["Matrix (MTRX)"],
    ["Ціна / NCAV", "45,122", "не проходить"],
    ["Макс. ціна за Гремом (2/3 NCAV), $", "0,112"],
    ["КИТАЙ"],
    ["Hello Group (MOMO)"],
    ["Ціна / NCAV", "0,530", "проходить фільтр"],
    ["Макс. ціна за Гремом (2/3 NCAV), $", "4,910"],
    ["Deswell (DSWL) — Макао (Китай)"],
    ["Ціна / NCAV", "0,531", "проходить фільтр"],
    ["Макс. ціна за Гремом (2/3 NCAV), $", "3,642"],
]


def test_parse_number_ukrainian_formats():
    assert st.parse_number("99,79") == 99.79
    assert st.parse_number("$129,86") == 129.86
    assert st.parse_number("1 244,9") == 1244.9
    assert st.parse_number(39.61) == 39.61
    assert st.parse_number("") is None
    assert st.parse_number("нема") is None


def test_parse_dcf_includes_new_four():
    entries = {e["symbol"]: e for e in st.parse_dcf_rows(DCF_ROWS)}
    assert entries["NVDA"]["buy_price"] == 99.79
    assert entries["NVDA"]["signal"] == "Тримати"
    assert entries["TSM"]["name"] == "Taiwan Semiconductor"
    assert entries["MC.PA"]["currency"] == "EUR"
    assert entries["MC.PA"]["market"] == "EU"
    assert entries["ROCK-B.CO"]["currency"] == "DKK"
    assert entries["ROCK-B.CO"]["market"] == "DK"
    # The four marks missing from the embedded list on 15.12.2026:
    assert entries["NVO"]["buy_price"] == 39.61
    assert entries["AZN"]["buy_price"] == 86.52
    assert entries["NXPI"]["buy_price"] == 124.84
    assert entries["ACN"]["buy_price"] == 190.43


def test_parse_ncav_only_passing():
    entries = {e["symbol"]: e for e in st.parse_ncav_rows(NCAV_ROWS)}
    assert "MTRX" not in entries
    assert entries["MOMO"]["buy_price"] == 4.91
    assert entries["DSWL"]["buy_price"] == 3.642


def test_fallback_without_credentials(monkeypatch):
    monkeypatch.delenv("GOOGLE_SERVICE_ACCOUNT_JSON", raising=False)
    st._cache.update(at=0.0, entries=None, error=None)
    assert st.fetch_thresholds(force=True) is None
    status = st.status()
    assert status["source"] == "embedded"
    assert "вбудовані" in status["message"]


def test_sheet_overrides_and_adds(tmp_path, monkeypatch):
    path = tmp_path / "watchlist.json"
    path.write_text(json.dumps([{"name": "Nvidia", "symbol": "NVDA",
                                  "market": "US", "buy_price": 1.0,
                                  "currency": "USD"}]), encoding="utf-8")
    monkeypatch.setattr(st, "fetch_thresholds",
                        lambda force=False: st.parse_dcf_rows(DCF_ROWS))
    entries = {e["symbol"]: e for e in prices.load_watchlist(path)}
    assert entries["NVDA"]["buy_price"] == 99.79  # sheet wins over stale mark
    assert entries["NVO"]["buy_price"] == 39.61   # new company added
    assert entries["ACN"]["buy_price"] == 190.43
