
import logging
import re
import requests
from .config import TAVILY_API_KEY

logger = logging.getLogger(__name__)


_SEARCH_SIGNALS = [
    "latest", "recent", "today", "this week", "this month", "right now",
    "current", "currently", "news", "price", "cost", "how much",
    "weather", "stock", "rate", "best", "top", "compare", "vs",
    "review", "2024", "2025", "2026", "who is", "what is the",
    "where can i", "find me", "look up", "search for",
    "find", "business", "businesses", "company", "companies", "store",
    "restaurant", "shop", "owner", "owners", "directory", "address",
    "phone", "contact", "near", "in olympia", "in seattle", "in wa",
    "local", "nearby",
]

_NO_SEARCH_PATTERNS = [
    "hi", "hello", "hey", "thanks", "thank you", "ok", "okay",
    "sure", "yes", "no", "great", "good", "got it", "understood",
    "bye", "goodbye", "help", "what can you do", "who are you",
]


def needs_search(prompt: str) -> bool:
    text = prompt.strip().lower()
    if len(text.split()) <= 3:
        for pat in _NO_SEARCH_PATTERNS:
            if text == pat or text.startswith(pat):
                return False
        if len(text.split()) <= 2:
            return False
    for signal in _SEARCH_SIGNALS:
        if signal in text:
            return True
    if "?" in text and len(text.split()) > 5:
        return True
    writing_tasks = [
        "write", "draft", "edit", "rewrite", "summarize",
        "explain", "calculate", "help me", "create a", "make a",
        "list", "give me", "suggest",
    ]
    for task in writing_tasks:
        if text.startswith(task):
            return False
    return len(text.split()) > 8


# ─────────────────────────────────────────
# BROWSER INTENT DETECTION
# ─────────────────────────────────────────

def detect_browser_intent(prompt: str) -> dict:
    """
    Detect if the user wants a browser action.
    Returns a dict with at minimum {"action": <str or None>}.
    """
    text = prompt.strip().lower()

    # ── register / sign up / login (Skill-First Override) ──────────────────────
    # We check these first so they aren't hijacked by generic URL navigation.
    form_signals = [r'\bregister\b', r'\bsign\s*up\b', r'\bcreate\s+account\b', r'\bjoin\b', r'\blogin\b', r'\bsign\s*in\b']
    if any(re.search(s, text) for s in form_signals):
        return {"action": None} # Forces LLM-based planning/skill-building

    # ── navigate / open / go to ────────────────────────────────────────────────
    nav_match = re.search(
        r'(?:open|go to|navigate to|visit|browse to|load|show me)?\s*'
        r'(https?://[^\s]+|[a-z0-9\-]+\.(?:com|org|net|io|gov|edu|co|ai|app|dev)[^\s]*)',
        text,
    )
    if nav_match or re.search(r'\b(open|go to|navigate to|visit)\b', text):
        # Extract URL-like token
        url_match = re.search(
            r'(https?://[^\s]+|[a-z0-9\-]+\.(?:com|org|net|io|gov|edu|co|ai|app|dev)[^\s]*)',
            text,
        )
        if url_match:
            return {"action": "navigate", "url": url_match.group(1)}

    # ── google search / search for ─────────────────────────────────────────────
    google_match = re.search(
        r'(?:search(?:\s+for)?|google(?:\s+for)?)\s+(.+)',
        text,
    )
    if google_match:
        query = google_match.group(1).strip().rstrip('.')
        return {"action": "search", "query": query}

    # ── click ──────────────────────────────────────────────────────────────────
    click_match = re.search(r'\bclick(?:\s+on)?\s+["\']?(.+?)["\']?$', text)
    if click_match:
        return {"action": "click", "target": click_match.group(1).strip()}

    # ── type into field ────────────────────────────────────────────────────────
    type_match = re.search(
        r'type\s+["\']?(.+?)["\']?\s+(?:in(?:to)?|on)\s+(.+)',
        text,
    )
    if type_match:
        return {
            "action": "type",
            "text": type_match.group(1).strip(),
            "target": type_match.group(2).strip(),
            "press_enter": bool(re.search(r'\b(and\s+)?(?:press|hit|submit)\b', text)),
        }

    # ── register / sign up / login (already handled above) ─────────────────────

    # ── read / what's on the page ──────────────────────────────────────────────
    if re.search(r"\b(read|what'?s? on|show|describe)\s+(the\s+)?page\b", text):
        return {"action": "read"}

    # ── close browser ──────────────────────────────────────────────────────────
    if re.search(r'\bclose\s+(the\s+)?browser\b', text):
        return {"action": "close"}

    return {"action": None}


TAVILY_QUERY_LIMIT = 200


def shorten_query(query: str, limit: int = TAVILY_QUERY_LIMIT) -> str:
    """Cut to Tavily's limit at a word boundary instead of rejecting.

    20 Dec 2026: a 314-char Adobe query was rejected whole and the
    search silently gave nothing. Shortened is better than none.
    """
    q = " ".join((query or "").split())
    if len(q) <= limit:
        return q
    cut = q[:limit].rsplit(" ", 1)[0].rstrip(" ,;:—-")
    logger.warning("Tavily query shortened %d -> %d chars",
                   len(q), len(cut))
    return cut


def _clean_domains(domains) -> list:
    out = []
    for d in domains or []:
        d = str(d).strip().lower().removeprefix("https://").removeprefix("http://").split("/")[0]
        if d and "." in d and " " not in d:
            out.append(d)
    return out[:10]


def _tavily_payload(query, max_results, include_domains, exclude_domains,
                    topic, time_range, search_depth) -> dict:
    payload = {"api_key": TAVILY_API_KEY, "query": query,
               "max_results": max_results}
    inc, exc = _clean_domains(include_domains), _clean_domains(exclude_domains)
    if inc:
        payload["include_domains"] = inc
    if exc:
        payload["exclude_domains"] = exc
    if topic in ("general", "news", "finance"):
        payload["topic"] = topic
    if time_range in ("day", "week", "month", "year"):
        payload["time_range"] = time_range
    if search_depth in ("basic", "advanced"):
        payload["search_depth"] = search_depth
    return payload


def search_web(query: str, max_results: int = 4, *,
               include_domains=None, exclude_domains=None,
               topic: str = "", time_range: str = "",
               search_depth: str = "", strict_query: bool = False) -> str | None:
    """Tavily search. strict_query (model-called): over-long query returns
    an instructive error so the model rewrites short, instead of silent
    truncation cutting key terms (30 Dec 2026, 1578-char query).
    Internal callers keep shortening. Domains/topic/time/depth pass
    through to Tavily when given and valid."""
    if not TAVILY_API_KEY:
        logger.warning("web_search: no Tavily key configured")
        return None
    try:
        max_results = int(max_results)
    except (TypeError, ValueError):
        max_results = 4
    max_results = max(1, min(max_results or 4, 10))
    q = " ".join((query or "").split())
    if strict_query and len(q) > TAVILY_QUERY_LIMIT:
        logger.warning("web_search strict query rejected: %d chars "
                       "> limit %d", len(q), TAVILY_QUERY_LIMIT)
        return (f"Запит задовгий: {len(q)} символів, ліміт "
                f"{TAVILY_QUERY_LIMIT}. Перепиши короткими англійськими "
                "ключовими словами і спробуй ще раз; кілька кутів - "
                "кілька окремих пошуків.")
    query = shorten_query(query)
    if not query:
        return None
    import time

    for attempt in range(2):
        try:
            resp = requests.post(
                "https://api.tavily.com/search",
                json=_tavily_payload(query, max_results, include_domains,
                                     exclude_domains, topic, time_range,
                                     search_depth),
                timeout=12,
            )
            resp.raise_for_status()
            results = resp.json().get("results", [])
            logger.info("web_search ok query_chars=%d results=%d "
                        "topic=%s depth=%s include=%s exclude=%s",
                        len(query), len(results), topic or "-",
                        search_depth or "-",
                        _clean_domains(include_domains),
                        _clean_domains(exclude_domains))
            if not results:
                return None
            lines = []
            for r in results[:max_results]:
                lines.append(
                    f"Source: {r.get('url', '')}\nTitle: {r.get('title', '')}\n{r.get('content', '')}"
                )
            return "\n\n---\n\n".join(lines)
        except requests.exceptions.Timeout:
            if attempt == 0:
                time.sleep(1.5)
                continue
            logger.warning("Tavily timeout query_chars=%d", len(query))
            return "[Search timed out — answering from memory]"
        except requests.exceptions.ConnectionError:
            logger.warning("Tavily unreachable (connection error)")
            return "[Search unavailable — answering from memory]"
        except requests.exceptions.HTTPError as e:
            logger.warning("Tavily HTTP error %s query_chars=%d", e, len(query))
            return None
        except Exception as e:
            logger.warning("Tavily unexpected error: %s: %s", type(e).__name__, e)
            if attempt == 0:
                time.sleep(1.5)
                continue
            return None
    return None
