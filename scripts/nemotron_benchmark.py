#!/usr/bin/env python3
"""
nemotron_benchmark.py — Drop-in benchmark for Nemotron efficiency in your live agent.

Usage:
    python nemotron_benchmark.py                         # hits agent-tikq.onrender.com
    python nemotron_benchmark.py --url http://localhost:8000
    python nemotron_benchmark.py --url https://agent-tikq.onrender.com --dry-run

Outputs:
    nemotron_benchmark_results.csv   — full scorecard
    nemotron_benchmark_summary.txt   — terminal-style report

Requires:  DATABASE_URL and AGENT_URL in .env  (or pass --url)
"""

from __future__ import annotations
import argparse, csv, json, os, sys, time, uuid
from datetime import datetime, timezone
from typing import Optional
import psycopg2
import requests
from dotenv import load_dotenv

load_dotenv()

# ── Config ────────────────────────────────────────────────────────────────────
DEFAULT_URL   = os.getenv("AGENT_URL", "https://agent-tikq.onrender.com")
DATABASE_URL  = os.getenv("DATABASE_URL", "")
TIMEOUT_S     = 180           # max wait per prompt (Nemotron can take up to 150s)
TRACE_LAG_S   = 5.0           # DB write is async in a thread — wait before querying
NVIDIA_ROLES  = {"synthesis", "summarize", "research", "deep_plan"}
POISON        = {"cannot", "unable", "cant", "limitation", "incapable",
                 "failed", "error", "blocked", "timeout", "captcha"}

# ── Benchmark prompts — each targets a specific role ────────────────────────
PROMPTS = [
    # ── NVIDIA roles ──────────────────────────────────────────────────────────
    {
        "label":       "synthesis_basic",
        "expected_role": "synthesis",
        "prompt": (
            "Here is a collection of research notes gathered from multiple sources:\n"
            "- Gallery A accepts oil painting submissions in September, requires 10 images.\n"
            "- Gallery B focuses on digital art and contemporary mixed media.\n"
            "- Gallery C represents emerging Pacific Northwest artists, quarterly reviews.\n"
            "- Gallery D prefers abstract expressionism, no submission fee.\n"
            "- Gallery E has a waitlist, last opened for submissions in 2024.\n"
            "Synthesize this into a clear ranked list of which galleries to contact first "
            "for an oil painter seeking representation in Portland."
        ),
    },
    {
        "label":       "synthesis_long_context",
        "expected_role": "synthesis",
        "prompt": (
            "Condense the following into 5 key facts for an artist portfolio strategy:\n"
            + ("Art galleries in the Pacific Northwest typically require a body of work of at least "
               "15-20 pieces showing coherent thematic direction. " * 12)
            + "\nWhat are the most actionable takeaways?"
        ),
    },
    {
        "label":       "deep_plan_complex",
        "expected_role": "deep_plan",
        "prompt": (
            "Create a detailed step-by-step research plan to find the top 10 contemporary art "
            "galleries in Portland, Oregon that represent emerging abstract painters, including "
            "their submission deadlines, commission rates, application requirements, and contact "
            "emails. Cross-reference multiple sources, compare each gallery's artist roster to "
            "identify which ones have represented artists with a similar style, and draft a "
            "personalized pitch email template. List all tools you will use for each step."
        ),
    },
    {
        "label":       "deep_plan_research_heavy",
        "expected_role": "deep_plan",
        "prompt": (
            "I need a multi-stage plan to: 1) research which art fairs accept self-represented "
            "artists in 2026, 2) find their application fees and deadlines, 3) compare booth costs "
            "across 5 major fairs, 4) identify which fairs have the highest foot traffic for "
            "contemporary painting buyers, 5) draft a budget spreadsheet outline. "
            "Plan each step with specific tools and sources."
        ),
    },
    {
        "label":       "research_galleries",
        "expected_role": "research",
        "prompt": (
            "Research the submission requirements for Froelick Gallery and Nationale gallery "
            "in Portland Oregon. I need their open call dates, preferred mediums, and how to "
            "submit. Use web search to find their current 2026 policies."
        ),
    },
    {
        "label":       "research_art_fairs",
        "expected_role": "research",
        "prompt": (
            "Search and summarize the application process and deadlines for the Seattle Art Fair "
            "and the LA Art Show for independent artists in 2026."
        ),
    },
    # ── OpenRouter roles — baseline / control group ───────────────────────────
    {
        "label":       "general_question",
        "expected_role": "general",
        "prompt": "What is the typical commission percentage an art gallery takes from a sale?",
    },
    {
        "label":       "general_advice",
        "expected_role": "general",
        "prompt": (
            "What should an artist include in a portfolio submission email to a gallery "
            "they have never contacted before?"
        ),
    },
    {
        "label":       "checker_yesno",
        "expected_role": "checker",
        "prompt": "Is Froelick Gallery in Portland still operating as of 2025?",
    },
    {
        "label":       "planner_simple",
        "expected_role": "planner",
        "prompt": "Search for the website of Blue Sky Gallery in Portland and find their submission page.",
    },
    # ── Summarize is triggered automatically after enough turns; we force it ──
    {
        "label":       "summarize_trigger",
        "expected_role": "summarize",
        "prompt": (
            "Please summarize our entire conversation so far into 5 bullet points covering "
            "the key facts, gallery names, decisions, and any pending tasks we discussed."
        ),
    },
    # ── Stress test: ambiguous — should it go to deep_plan or general? ────────
    {
        "label":       "stress_ambiguous",
        "expected_role": "general",
        "prompt": (
            "What are some good galleries to approach as a first-time exhibitor "
            "with a body of 20 abstract landscape paintings?"
        ),
    },
]

# ── HTTP helpers ──────────────────────────────────────────────────────────────

def discover_chat_endpoint(base_url: str) -> tuple[str, str]:
    """Try common endpoint patterns, return (url, method)."""
    candidates = [
        (f"{base_url}/api/chat", "post"),
        (f"{base_url}/chat",    "post"),
        (f"{base_url}/message", "post"),
        (f"{base_url}/ask",     "post"),
        (f"{base_url}/run",     "post"),
    ]
    for url, method in candidates:
        try:
            r = requests.options(url, timeout=5)
            if r.status_code < 500:
                return url, method
        except Exception:
            pass
    return candidates[0]   # fall back to /chat


def send_prompt(
    endpoint: str,
    session_id: str,
    prompt: str,
    dry_run: bool = False,
) -> tuple[str, str, float, bool]:
    """
    Send a prompt to the agent. Returns (response_text, provider, latency, success).
    Tries common request shapes until one works.
    """
    if dry_run:
        time.sleep(0.3)
        return f"[DRY-RUN] {prompt[:60]}...", "dry-run", 0.3, True

    payloads = [
        {"session_id": session_id, "message": prompt},
        {"session_id": session_id, "content": prompt},
        {"sessionId": session_id,  "message": prompt},
        {"id": session_id,         "message": prompt},
    ]
    t0 = time.perf_counter()
    last_err = None
    for payload in payloads:
        try:
            r = requests.post(endpoint, json=payload, timeout=TIMEOUT_S)
            latency = time.perf_counter() - t0
            if r.status_code == 200:
                data = r.json()
                text = (
                    data.get("response") or data.get("answer") or
                    data.get("message") or data.get("content") or
                    (data.get("choices", [{}])[0].get("message", {}).get("content", ""))
                    or str(data)
                )
                provider = data.get("provider", "unknown")
                return text, provider, latency, True
            last_err = f"HTTP {r.status_code}: {r.text[:200]}"
        except requests.exceptions.Timeout:
            return "TIMEOUT", "timeout", time.perf_counter() - t0, False
        except Exception as e:
            last_err = str(e)
    return f"REQUEST_FAILED: {last_err}", "error", time.perf_counter() - t0, False


# ── DB trace lookup ───────────────────────────────────────────────────────────

def get_traces_since(conn, since_ts: datetime, task_types: list[str] | None = None) -> list[dict]:
    """Pull llm_traces rows written after since_ts."""
    with conn.cursor() as cur:
        if task_types:
            cur.execute("""
                SELECT ts, task_type, provider, test_mode, response
                FROM llm_traces
                WHERE ts >= %s AND task_type = ANY(%s)
                ORDER BY ts ASC
            """, (since_ts, task_types))
        else:
            cur.execute("""
                SELECT ts, task_type, provider, test_mode, response
                FROM llm_traces
                WHERE ts >= %s
                ORDER BY ts ASC
            """, (since_ts,))
        rows = cur.fetchall()
    return [
        {"ts": r[0], "task_type": r[1], "provider": r[2],
         "test_mode": r[3], "response": r[4]}
        for r in rows
    ]


# ── Scoring ───────────────────────────────────────────────────────────────────

def score_output(response: str, expected_role: str) -> dict:
    """Heuristic quality score 0–100."""
    if not response or response.startswith("TIMEOUT") or response.startswith("REQUEST_FAILED"):
        return {"quality": 0, "length": 0, "has_poison": False, "has_content": False}

    length     = len(response)
    has_poison = any(p in response.lower() for p in POISON)
    has_content = length > 80

    # Role-specific length expectations
    min_expected = {
        "synthesis": 200, "deep_plan": 300, "research": 150,
        "summarize": 100, "general": 80, "checker": 5, "planner": 80,
    }.get(expected_role, 80)

    length_score = min(100, int(length / min_expected * 60))
    poison_penalty = 30 if has_poison else 0
    quality = max(0, min(100, length_score - poison_penalty + (10 if has_content else 0)))

    return {
        "quality":     quality,
        "length":      length,
        "has_poison":  has_poison,
        "has_content": has_content,
    }


def provider_hit(provider: str, expected_role: str) -> bool:
    """True if the call was served by the expected provider tier."""
    if expected_role in NVIDIA_ROLES:
        return "NVIDIA" in (provider or "")
    return True   # non-NVIDIA roles: any provider is a hit


# ── Main ──────────────────────────────────────────────────────────────────────

def run(args):
    base_url = args.url.rstrip("/")
    dry_run  = args.dry_run

    # Connect to DB if available
    db_conn = None
    if DATABASE_URL and not dry_run:
        try:
            db_conn = psycopg2.connect(DATABASE_URL)
            db_conn.autocommit = True
            print("✅ DB connected — will pull live traces after each call.")
        except Exception as e:
            print(f"⚠️ DB connection failed ({e}) — routing analysis disabled.")

    endpoint, _ = discover_chat_endpoint(base_url)
    print(f"🔗 Endpoint: {endpoint}")

    # Fresh session per benchmark run
    session_id = f"bench-{uuid.uuid4().hex[:8]}"
    print(f"🆔 Session:  {session_id}")
    print(f"📋 Running {len(PROMPTS)} benchmark prompts..\n")

    results = []

    for i, p in enumerate(PROMPTS, 1):
        label         = p["label"]
        expected_role = p["expected_role"]
        prompt        = p["prompt"]

        print(f"[{i:02}/{len(PROMPTS)}] {label:<30} (expects: {expected_role})", end=" ", flush=True)

        call_ts = datetime.now(timezone.utc)
        response, provider_from_api, latency, success = send_prompt(endpoint, session_id, prompt, dry_run=dry_run)

        # Wait for async trace thread to write to DB
        traces = []
        if db_conn:
            try:
                time.sleep(TRACE_LAG_S)
                traces = get_traces_since(db_conn, call_ts)
            except Exception as e:
                print(f" (DB trace lookup failed: {e})", end="", flush=True)

        # Find the provider that handled the NVIDIA-role tasks
        actual_provider = "unknown"
        trace_task      = "unknown"
        if traces:
            # Prefer the trace matching expected_role; else take the last one
            matching = [t for t in traces if t["task_type"] == expected_role]
            chosen   = matching[-1] if matching else traces[-1]
            actual_provider = chosen["provider"]
            trace_task      = chosen["task_type"]
        
        # Fallback to API-reported provider if DB trace lookup failed
        # Use case-insensitive check for 'unknown'
        if actual_provider.lower() == "unknown" and provider_from_api.lower() != "unknown":
            actual_provider = provider_from_api

        hit  = provider_hit(actual_provider, expected_role)
        sc   = score_output(response, expected_role)
        flag = "✅" if hit else "⚠️ "

        print(f"{flag} provider={actual_provider:<30} latency={latency:.1f}s  quality={sc['quality']}")

        results.append({
            "label":           label,
            "expected_role":   expected_role,
            "trace_task":      trace_task,
            "actual_provider": actual_provider,
            "nvidia_hit":      hit,
            "latency_s":       round(latency, 2),
            "quality_score":   sc["quality"],
            "response_len":    sc["length"],
            "has_poison":      sc["has_poison"],
            "success":         success,
            "response_preview": (response or "")[:120].replace("\n", " "),
        })

    # ── CSV export ─────────────────────────────────────────────────────────────
    csv_path = "nemotron_benchmark_results.csv"
    if results:
        fieldnames = list(results[0].keys())
        with open(csv_path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(results)

    # ── Summary ────────────────────────────────────────────────────────────────
    nvidia_tasks   = [r for r in results if r["expected_role"] in NVIDIA_ROLES]
    non_nvidia     = [r for r in results if r["expected_role"] not in NVIDIA_ROLES]
    nvidia_hits    = sum(1 for r in nvidia_tasks if r["nvidia_hit"])
    hit_rate       = nvidia_hits / len(nvidia_tasks) * 100 if nvidia_tasks else 0
    avg_lat_nvidia = (sum(r["latency_s"] for r in nvidia_tasks) / len(nvidia_tasks)) if nvidia_tasks else 0
    avg_lat_other  = (sum(r["latency_s"] for r in non_nvidia) / len(non_nvidia)) if non_nvidia else 0
    avg_quality    = sum(r["quality_score"] for r in results) / len(results) if results else 0
    fallbacks      = [r for r in nvidia_tasks if not r["nvidia_hit"]]

    summary = f"""
╔══════════════════════════════════════════════════════════╗
║          NEMOTRON BENCHMARK SCORECARD                    ║
║          {datetime.now().strftime("%Y-%m-%d %H:%M")}  session={session_id}     ║
╚══════════════════════════════════════════════════════════╝

ROUTING EFFICIENCY
  Nemotron hit rate     : {hit_rate:.1f}%  ({nvidia_hits}/{len(nvidia_tasks)} NVIDIA-role calls)
  Fallback count        : {len(fallbacks)} calls served by non-NVIDIA provider
  Avg latency (NVIDIA)  : {avg_lat_nvidia:.1f}s
  Avg latency (other)   : {avg_lat_other:.1f}s
  Avg quality score     : {avg_quality:.0f}/100

PER-ROLE BREAKDOWN
{"Role":<22} {"Expected Provider":<12} {"Actual Provider":<32} {"Hit":<5} {"Lat":>6} {"Qual":>5}
{"─"*85}"""

    for r in results:
        ep = "NVIDIA" if r["expected_role"] in NVIDIA_ROLES else "OpenRouter"
        flag = "✅" if r["nvidia_hit"] else "⚠️ "
        summary += f"\n{r['label']:<22} {ep:<12} {r['actual_provider']:<32} {flag:<5} {r['latency_s']:>5.1f}s {r['quality_score']:>4}"

    if fallbacks:
        summary += f"\n\nFALLBACK DETAILS"
        for r in fallbacks:
            summary += f"\n  ⚠️  {r['label']} → served by {r['actual_provider']} (expected NVIDIA)"
            summary += f"\n     preview: {r['response_preview'][:80]!r}"

    summary += f"""

RECOMMENDATIONS
  {'✅ Nemotron is the primary synthesis engine — hit rate looks healthy.' if hit_rate >= 80 else '⚠️ Hit rate below 80% — check NVIDIA_API_KEY, timeout config, and fallback logs.'}
  {'✅ Latency within acceptable range.' if avg_lat_nvidia < 60 else f'⚠️ Avg NVIDIA latency {avg_lat_nvidia:.0f}s — consider raising timeout for synthesis/deep_plan.'}
  {'✅ Output quality healthy.' if avg_quality >= 60 else '⚠️ Quality scores low — check response length and poison-signal rate.'}

Full results saved to: {csv_path}
"""

    print(summary)

    with open("nemotron_benchmark_summary.txt", "w", encoding="utf-8") as f:
        f.write(summary)

    if db_conn:
        db_conn.close()

    return results


# ── CLI ────────────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Nemotron benchmark for agent LLM efficiency")
    parser.add_argument("--url",     default=DEFAULT_URL,  help="Agent base URL")
    parser.add_argument("--dry-run", action="store_true",  help="Simulate without hitting the API")
    args = parser.parse_args()
    run(args)
