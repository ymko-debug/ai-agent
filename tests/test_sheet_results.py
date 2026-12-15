from core.sheet_results import parse_result_rows, strip_json_block, append_rows, RESULTS_TAB
ANS='''Звіт.\n```json\n[{"company":"Adobe","ticker":"ADBE","price":"205.33","pe":"30","loss_years":"нема","verdict":"проходить","trouble":"зовні","source":"stockanalysis.com"}]\n```'''
def test_parse():
    rows=parse_result_rows(ANS, today="2026-12-15")
    assert rows==[["2026-12-15","Adobe","ADBE","205.33","30","нема","проходить","зовні","stockanalysis.com"]]
    assert "json" not in strip_json_block(ANS)
def test_no_json():
    assert parse_result_rows("без json")==[]
    ok,msg=append_rows([])
    assert not ok
def test_tab_constant():
    assert RESULTS_TAB=="Відсів агента"
