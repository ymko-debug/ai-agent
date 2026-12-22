from core.taiwan_netnet import candidates, _roc_date

def bal(code, ca, tl, treasury="0"):
    return {"公司代號": code, "公司名稱": f"Co{code}", "流動資產": str(ca),
            "負債總計": str(tl), "年度": "115", "季別": "3",
            "母公司暨子公司所持有之母公司庫藏股股數（單位：股）": treasury}

def inc(code, profit):
    return {"公司代號": code, "淨利（淨損）歸屬於母公司業主": str(profit),
            "營業收入": "1000", "基本每股盈餘（元）": "1.0"}

def bas(code, shares):
    return {"公司代號": code, "已發行普通股數或TDR原股發行股數": str(shares)}

def pr(code, price):
    return {"Code": code, "Name": f"Co{code}", "ClosingPrice": str(price),
            "Date": "1151221", "TradeVolume": "10000"}

def test_gates():
    # amounts thousand TWD: NCAV=(2000-1000)*1000=1e6, shares 100k-0
    # NCAV/share=10, price 5 ratio .5 pass
    balance = [bal("1101", 2000, 1000), bal("1102", 500, 1000),
               bal("1103", 2000, 1000), bal("1104", 2000, 1000),
               bal("1105", 2000, 1000)]
    income = [inc("1101", 50), inc("1102", 50), inc("1103", -10),
              inc("1104", 50), inc("1105", 50)]  # 1103 loss
    basics = [bas(c, 100000) for c in ("1101", "1102", "1103", "1104")]
    prices = [pr("1101", 5), pr("1102", 5), pr("1103", 5),
              pr("1104", 15), pr("1105", 5)]  # 1104 ratio>1, 1105 no basics
    out = candidates(balance, income, basics, prices)
    assert [c["ticker"] for c in out] == ["1101.TW"]
    assert out[0]["ncav_per_share"] == 10.0
    assert out[0]["ratio"] == 0.5
    assert out[0]["period"] == "2026Q3"
    assert out[0]["price_date"] == "2026-12-21"

def test_treasury_subtracted():
    out = candidates([bal("1101", 2000, 1000, treasury="50000")],
                     [inc("1101", 50)], [bas("1101", 100000)],
                     [pr("1101", 5)])
    assert out[0]["shares"] == 50000
    assert out[0]["ncav_per_share"] == 20.0

def test_roc_date():
    assert _roc_date("1151221") == "2026-12-21"
    assert _roc_date("") is None

def test_wired_nightly_and_tools():
    nightly = open("core/nightly.py", encoding="utf-8").read()
    tools = open("core/chat_tools.py", encoding="utf-8").read()
    fin = open("core/financials.py", encoding="utf-8").read()
    assert "screen_taiwan_companies" in nightly
    assert "screen_taiwan_companies" in tools
    assert ".TW" in fin
