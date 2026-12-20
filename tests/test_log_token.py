import logging, pathlib
def test_httpx_info_suppressed():
    src = pathlib.Path("main.py").read_text()
    assert 'logging.getLogger("httpx").setLevel(logging.WARNING)' in src
    assert 'logging.getLogger("httpcore").setLevel(logging.WARNING)' in src
