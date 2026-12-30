from unittest.mock import MagicMock, patch
import core.search as search
from core.research_fetch import fetch_url, html_to_text, validate_public_url
from core.edgar_fred import edgar_read
from core.runner import classify_task
from core.chat_tools import TOOLS

def test_tools_registered():
    names={t["function"]["name"] for t in TOOLS}
    assert {"fetch_url","edgar_read","web_search"} <= names

def test_strict_query_error_not_truncation(monkeypatch):
    monkeypatch.setattr(search,"TAVILY_API_KEY","x")
    out=search.search_web("word "*100, strict_query=True)
    assert "Задовгий" in out or "задовгий" in out

def test_payload_params():
    p=search._tavily_payload("q",10,["https://sec.gov/x"],["bad.com"],"finance","month","advanced")
    assert p["include_domains"]==["sec.gov"] and p["topic"]=="finance"
    assert p["time_range"]=="month" and p["search_depth"]=="advanced"
    p2=search._tavily_payload("q",5,None,None,"junk","junk","junk")
    assert "topic" not in p2 and "search_depth" not in p2

def test_fetch_blocks_private_and_schemes():
    assert validate_public_url("file:///etc/passwd")
    assert validate_public_url("http://127.0.0.1/admin")
    assert validate_public_url("http://user:pass@example.com/")
    assert "не публічний" in fetch_url("http://10.0.0.5/")

def test_fetch_extracts_text():
    resp=MagicMock(status_code=200,headers={"Content-Type":"text/html"},encoding="utf-8")
    resp.iter_content=lambda n:[b"<html><head><title>t</title></head><body><script>x()</script><p>Revenue 42</p></body></html>"]
    with patch("core.research_fetch._host_is_public",return_value=True), \
         patch("core.research_fetch.requests.get",return_value=resp):
        out=fetch_url("https://example.com/ir")
    assert "Revenue 42" in out and "x()" not in out and "Source:" in out

def test_fetch_redirect_revalidated():
    resp=MagicMock(status_code=302,headers={"Location":"http://127.0.0.1/"})
    with patch("core.research_fetch._host_is_public",side_effect=[True,False]), \
         patch("core.research_fetch.requests.get",return_value=resp):
        out=fetch_url("https://example.com/")
    assert "не публічний" in out

def test_edgar_read_rejects_non_sec():
    assert "тільки" in edgar_read("https://example.com/Archives/x.htm")

def test_edgar_read_phrase_context():
    resp=MagicMock(text="<html><body>"+"a "*500+"segment revenue 123 "+"b "*500+"</body></html>",
                   content=b"x")
    resp.raise_for_status=lambda:None
    with patch("core.edgar_fred.requests.get",return_value=resp):
        out=edgar_read("https://www.sec.gov/Archives/edgar/data/1/2/doc.htm",phrase="segment revenue")
    assert "segment revenue 123" in out and "Збігів" in out

def test_research_routing_analytical():
    assert classify_task("Яка частка ринку у секторі напівпровідників?")=="analytical"
    assert classify_task("research semiconductor sector")=="analytical"
    assert classify_task("привіт")=="fast"

def test_html_to_text_strips():
    assert html_to_text("<p>hi</p><style>.x{}</style>")=="hi"
