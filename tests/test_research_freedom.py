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
    # Guaranteed over the real limit, and network patched out: this
    # test must never make a live Tavily call whatever the constant.
    long_query="word "*(search.TAVILY_QUERY_LIMIT+1)
    with patch("core.search.requests.post") as post:
        out=search.search_web(long_query, strict_query=True)
    post.assert_not_called()
    assert "Задовгий" in out or "задовгий" in out

def test_query_limit_description_consistent():
    desc=[t["function"]["description"] for t in TOOLS
          if t["function"]["name"]=="web_search"][0]
    assert f"max {search.TAVILY_QUERY_LIMIT} chars" in desc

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
    # CGNAT shared address space: is_global gate must refuse it.
    assert validate_public_url("http://100.64.0.1/")
    assert validate_public_url("http://192.0.2.1/")  # TEST-NET, non-global

def test_fetch_standard_ports_only():
    with patch("core.research_fetch._host_is_public",return_value=True):
        assert validate_public_url("https://example.com/") is None
        assert validate_public_url("https://example.com:443/") is None
        assert validate_public_url("http://example.com:80/") is None
        assert "порт" in validate_public_url("https://example.com:8443/")
        assert "порт" in validate_public_url("https://example.com:99999/")

def test_fetch_scheme_port_pairing():
    with patch("core.research_fetch._host_is_public",return_value=True):
        assert validate_public_url("http://example.com:80/") is None
        assert validate_public_url("https://example.com:443/") is None
        # Standard port, wrong scheme: refused.
        assert "порт" in validate_public_url("https://example.com:80/")
        assert "порт" in validate_public_url("http://example.com:443/")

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

def _edgar_resp(body: bytes, headers=None):
    resp=MagicMock(headers=headers or {},encoding="utf-8")
    resp.raise_for_status=lambda:None
    resp.iter_content=lambda n:[body]
    return resp

def test_edgar_read_phrase_context():
    body=("<html><body>"+"a "*500+"segment revenue 123 "
          +"b "*500+"</body></html>").encode()
    with patch("core.edgar_fred.requests.get",
               return_value=_edgar_resp(body)) as get:
        out=edgar_read("https://www.sec.gov/Archives/edgar/data/1/2/doc.htm",phrase="segment revenue")
    assert get.call_args.kwargs.get("stream") is True
    assert get.call_args.kwargs.get("allow_redirects") is False
    assert "segment revenue 123" in out and "Збігів" in out

def test_edgar_read_rejects_scheme():
    assert "тільки" in edgar_read("ftp://www.sec.gov/Archives/x.htm")
    assert "тільки" in edgar_read("file:///Archives/x.htm")

def test_edgar_read_redirect_refused():
    resp=MagicMock(status_code=302,encoding="utf-8",
                   headers={"Location":"https://evil.example/x.htm"})
    resp.raise_for_status=lambda:None
    with patch("core.edgar_fred.requests.get",return_value=resp) as get:
        out=edgar_read("https://www.sec.gov/Archives/edgar/data/1/2/doc.htm")
    assert get.call_args.kwargs.get("allow_redirects") is False
    assert "редірект" in out and "302" in out
    resp.close.assert_called()
    resp.iter_content.assert_not_called()

def test_edgar_read_scheme_port_pairing():
    with patch("core.edgar_fred.requests.get") as get:
        assert "тільки" in edgar_read("https://www.sec.gov:80/Archives/x.htm")
        assert "тільки" in edgar_read("http://www.sec.gov:443/Archives/x.htm")
        assert "тільки" in edgar_read("https://www.sec.gov:99999/Archives/x.htm")
    get.assert_not_called()

def test_edgar_read_stream_cap_content_length():
    resp=_edgar_resp(b"x",{"Content-Length":"9000000"})
    with patch("core.edgar_fred.requests.get",return_value=resp):
        out=edgar_read("https://www.sec.gov/Archives/edgar/data/1/2/big.htm")
    assert "8 МБ" in out
    resp.close.assert_called()

def test_edgar_read_stream_cap_while_reading():
    resp=MagicMock(headers={},encoding="utf-8")
    resp.raise_for_status=lambda:None
    resp.iter_content=lambda n:[b"x"*5_000_000,b"y"*5_000_000]
    with patch("core.edgar_fred.requests.get",return_value=resp):
        out=edgar_read("https://www.sec.gov/Archives/edgar/data/1/2/big.htm")
    assert "8 МБ" in out
    resp.close.assert_called()

def test_research_routing_analytical():
    assert classify_task("Яка частка ринку у секторі напівпровідників?")=="analytical"
    assert classify_task("research semiconductor sector")=="analytical"
    assert classify_task("привіт")=="fast"

def test_html_to_text_strips():
    assert html_to_text("<p>hi</p><style>.x{}</style>")=="hi"

def test_html_to_text_table_tabs():
    out=html_to_text("<table><tr><th>Item</th><th>2025</th></tr>"
                     "<tr><td>Revenue</td><td>42</td></tr>"
                     "<tr><td>Profit</td><td>7</td></tr></table>")
    assert out=="Item\t2025\nRevenue\t42\nProfit\t7"

def test_fetch_bad_max_chars_no_crash():
    resp=MagicMock(status_code=200,headers={"Content-Type":"text/html"},encoding="utf-8")
    resp.iter_content=lambda n:[b"<p>Revenue 42</p>"]
    with patch("core.research_fetch._host_is_public",return_value=True), \
         patch("core.research_fetch.requests.get",return_value=resp):
        out=fetch_url("https://example.com/ir",max_chars="lots")
    assert "Revenue 42" in out
