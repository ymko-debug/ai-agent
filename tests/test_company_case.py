"""Company case template tests, fake sheet, no live calls."""
import re
import pytest
from core import company_case as cc
from core.sheet_thresholds import parse_dcf_rows

CASE = {"company": "Adobe", "ticker": "ADBE", "price": 205.09,
        "price_date": "2026-12-18", "wonderful_score": 85,
        "management": "новий CEO з грудня 2026",
        "current_assets_m": 9158, "total_liabilities_m": 18217,
        "shares_m": 389.2, "revenue_m": 23769, "ocf_m": 10031,
        "capex_m": 179, "growth_pct": 5, "discount_pct": 10,
        "terminal_pct": 2, "dcf_assumptions": "FCF база з 10-K",
        "dcf_value": 320.46, "verdict": "Купувати",
        "conclusion": "нижче межі", "sources": "SEC EDGAR, Yahoo 2026-12-18"}


def test_block_formulas_words_and_parser():
    block, err = cc.build_case_block(CASE, start_row=101)
    assert err == ""
    by_label = {r[0]: r for r in block if r[0]}
    # OCF rows[10] -> sheet row 111, capex 112, value rows[17] -> 118
    assert by_label["Вільний потік FCF, млн"][1] == "=B111-B112"
    assert "10031 − 179 = 9852" in by_label["Вільний потік FCF, млн"][2]
    assert by_label["Ціна купівлі (запас 30% від вартості)"][1] == "=B118*0.7"
    assert "320.46 × 0,7 = 224.32" in by_label["Ціна купівлі (запас 30% від вартості)"][2]
    assert by_label["Блок чудової компанії, %"][2] == "зелена"
    # price-watch parser reads the block once formulas are evaluated
    evaluated = [[r[0], 9852 if str(r[1]).startswith("=B111") else
                  224.32 if str(r[1]).endswith("*0.7") else r[1], r[2]]
                 for r in block]
    entries = parse_dcf_rows(evaluated)
    assert entries[0]["symbol"] == "ADBE"
    assert entries[0]["buy_price"] == 224.32
    assert entries[0]["signal"] == "Купувати"


def test_missing_data_empty_not_invented():
    block, err = cc.build_case_block(
        {"company": "X", "ticker": "XXX", "price_date": "2026-12-20",
         "sources": "SEC"}, start_row=1)
    assert err == ""
    by_label = {r[0]: r for r in block if r[0]}
    assert by_label["Вільний потік FCF, млн"][1] == ""
    assert by_label["Ціна купівлі (запас 30% від вартості)"][1] == ""
    assert by_label["Ціна акції, $"][1] == ""


def test_guards():
    for bad in ({"company": "X", "ticker": "XXX", "sources": "s"},
                {"company": "X", "ticker": "XXX", "price_date": "2026-12-20"},
                dict(CASE, wonderful_score=101),
                dict(CASE, dcf_value=-1),
                dict(CASE, price="дорого")):
        block, err = cc.build_case_block(bad, start_row=1)
        assert block is None and err


class FakeSheet:
    def __init__(self, rows):
        self.rows = [list(r) for r in rows]
        self.writes = 0

    def read(self, sheet_id, token):
        return [list(r) for r in self.rows]

    def batch(self, sheet_id, token, requests):
        req = requests[0]["insertDimension"]["range"]
        while len(self.rows) < req["startIndex"]:
            self.rows.append(["", "", ""])
        for _ in range(req["endIndex"] - req["startIndex"]):
            self.rows.insert(req["startIndex"], ["", "", ""])

    def write(self, sheet_id, token, start0, values):
        self.writes += 1
        for i, row in enumerate(values):
            out = []
            for cell in row:
                m = re.match(r"=B(\d+)-B(\d+)$", str(cell))
                m2 = re.match(r"=B(\d+)\*0\.7$", str(cell))
                if m:  # Sheets evaluates the live formula
                    cell = (float(self.rows[int(m.group(1)) - 1][1])
                            - float(self.rows[int(m.group(2)) - 1][1]))
                elif m2:
                    cell = float(self.rows[int(m2.group(1)) - 1][1]) * 0.7
                out.append(cell)
            self.rows[start0 + i] = out


@pytest.fixture
def fake(monkeypatch):
    sheet = FakeSheet([["Nvidia (NVDA) — оцінка DCF: x", "", ""],
                       ["Ціна купівлі (запас 30% від вартості)", "99,79", ""]])
    monkeypatch.setattr(cc, "_api", lambda: (("sheet", "token"), ""))
    monkeypatch.setattr(cc, "_read", sheet.read)
    monkeypatch.setattr(cc, "_gid", lambda s, t: 7)
    monkeypatch.setattr(cc, "_batch", sheet.batch)
    monkeypatch.setattr(cc, "_write", sheet.write)
    return sheet


def test_record_appends_and_verifies(fake):
    ok, msg = cc.record_company_case(CASE)
    assert ok, msg
    assert "рядок 4" in msg and "224.32" in msg
    labels = {r[0]: r[1] for r in fake.rows if r and r[0]}
    assert labels["Вільний потік FCF, млн"] == 9852
    assert labels["Ціна купівлі (запас 30% від вартості)"] == pytest.approx(224.322)


def test_no_overwrite_existing_ticker(fake):
    ok, msg = cc.record_company_case(dict(CASE, company="Nvidia", ticker="NVDA"))
    assert not ok and "не перезаписую" in msg
    assert fake.writes == 0
