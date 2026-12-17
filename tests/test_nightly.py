from unittest.mock import patch
from core.nightly import run_nightly

def test_nightly_quiet():
    with patch("core.nightly._price_section", return_value=""), \
         patch("core.nightly._memory_section", return_value=""), \
         patch("core.nightly._corrections_section", return_value=""), \
         patch("core.nightly._netnet_section", return_value=""), \
         patch("core.nightly._improvement_section", return_value=""):
        r = run_nightly()
    assert "спокійно" in r["text"]
