# scripts/verify_rc20.py
import sys, os, time
sys.path.append(os.getcwd())

from core.browser import _get_session_page, _is_page_poisoned, browser_close
import logging

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("verify_rc20")

def test_health_check():
    session_id = "test-rc20"
    
    print("\n--- Phase 1: Normal Navigation ---")
    page = _get_session_page(session_id)
    page.goto("https://example.com")
    print(f"Initial URL: {page.url}")
    print(f"Is Poisoned: {_is_page_poisoned(page)}")
    
    print("\n--- Phase 2: Simulating Poison (CAPTCHA in Title) ---")
    # We'll use a data URL to simulate a block page
    poison_html = "<html><head><title>Verify you are human - CAPTCHA</title></head><body>Access Denied</body></html>"
    page.goto(f"data:text/html,{poison_html}")
    print(f"Poisoned URL: {page.url}")
    print(f"Is Poisoned: {_is_page_poisoned(page)}")
    
    print("\n--- Phase 3: Triggering Health Check ---")
    print("Requesting session page again (should trigger reset)...")
    new_page = _get_session_page(session_id)
    
    # Check if a reset happened (the new page should NOT be the poison data URL)
    print(f"New Page URL: {new_page.url}")
    if new_page.url == "about:blank" or new_page.url == "https://example.com": # about:blank is default for new page
        print("✅ PASS: Browser context was reset.")
    else:
        print(f"❌ FAIL: Browser context was NOT reset. URL is still {new_page.url}")

    browser_close(session_id)

if __name__ == "__main__":
    test_health_check()
