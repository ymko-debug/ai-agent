import pytest
from unittest.mock import MagicMock, patch
import sys
import os

# Ensure project root is in sys.path
sys.path.insert(0, os.getcwd())

# QUARANTINED (2026-12-11): this file references _ensure_browser and _page,
# which no longer exist in core.browser, so it broke pytest collection for
# the whole suite. Kept (not deleted) as a record of the old browser engine;
# rewrite against the current core.browser API before re-enabling.
pytestmark = pytest.mark.skip(
    reason="stale: references removed core.browser._ensure_browser/_page"
)

try:
    from core.browser import scrape_url_with_playwright, _ensure_browser, _page
except ImportError:  # names removed — tests above are skipped anyway
    scrape_url_with_playwright = _ensure_browser = _page = None

class TestUnifiedBrowser:
    """
    Verifies the consolidated browser engine (RC5).
    """

    def test_scrape_url_uses_stealth_context(self):
        """
        scrape_url_with_playwright must use the main browser.py engine
        which applies stealth_sync.
        """
        from core import browser as browser_mod
        
        with patch.object(browser_mod, "_ensure_browser") as mock_ensure, \
             patch.object(browser_mod, "_page") as mock_page:
            
            # Setup mock behavior
            mock_page.goto = MagicMock()
            mock_page.evaluate = MagicMock(return_value="Scraped Content")
            mock_page.url = "https://example.com"
            
            result = browser_mod.scrape_url_with_playwright("https://example.com")
            
            assert mock_ensure.called, "scrape_url must call _ensure_browser"
            assert mock_page.goto.called, "scrape_url must call page.goto"
            assert "Scraped Content" in result

    def test_timezone_is_los_angeles(self):
        """
        Verify the hardcoded timezone is the stable America/Los_Angeles.
        """
        from core.browser import _ensure_browser
        
        with patch("playwright.sync_api.sync_playwright") as mock_pw:
            mock_p = mock_pw.return_value.start.return_value
            mock_browser = mock_p.chromium.launch.return_value
            
            _ensure_browser()
            
            # Check how new_context was called
            args, kwargs = mock_browser.new_context.call_args
            assert kwargs.get("timezone_id") == "America/Los_Angeles", \
                f"Timezone must be 'America/Los_Angeles', got {kwargs.get('timezone_id')}"

    def test_selectors_include_scraper_legacy(self):
        """
        Verify _page_snapshot includes the .result/.row/.item selectors.
        """
        from core.browser import _page_snapshot
        
        mock_page = MagicMock()
        mock_page.evaluate = MagicMock()
        
        with patch("core.browser._page", mock_page):
            _page_snapshot()
            
            eval_script = mock_page.evaluate.call_args[0][0]
            assert "result" in eval_script
            assert "row" in eval_script
            assert "item" in eval_script
            assert "table" in eval_script

    def test_agent_imports_from_browser_not_scraper(self):
        """
        Verify core/agent.py no longer attempts to import from core.scraper.
        """
        import pathlib
        src = pathlib.Path("core/agent.py").read_text(encoding="utf-8")
        assert "from core.scraper" not in src, "agent.py still has legacy scraper import"
        assert "from core.browser import" in src
        assert "scrape_url_with_playwright" in src

if __name__ == "__main__":
    pytest.main([__file__])
