import os
from dotenv import load_dotenv
load_dotenv()

# ── API Keys ──────────────────────────────────────────────────────────────────
CLAUDE_API_KEY     = os.environ.get("ANTHROPIC_API_KEY", "")
OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY", "")
TAVILY_API_KEY     = os.environ.get("TAVILY_API_KEY", "")
NVIDIA_API_KEY     = os.environ.get("NVIDIA_API_KEY", "")

# ── WhatsApp API (Meta Cloud) ──────────────────────────────────────────────────
WA_TOKEN        = os.getenv("WA_TOKEN", "")
WA_PHONE_ID     = os.getenv("WA_PHONE_ID", "")
WA_APP_SECRET   = os.getenv("WA_APP_SECRET", "")
WA_VERIFY_TOKEN = os.getenv("WA_VERIFY_TOKEN", "")

TEST_MODE = os.getenv("TEST_MODE", "false").lower() == "true"

# ── Parked features ───────────────────────────────────────────────────────────
# Kept in the codebase, but disabled by default while the agent is simplified
# to its WhatsApp core + document reading. Set the matching env var to "true"
# to re-enable a feature deliberately.
def _env_flag(name: str) -> bool:
    return os.getenv(name, "false").strip().lower() in {"1", "true", "yes", "on"}

ENABLE_LEADS = _env_flag("ENABLE_LEADS")
ENABLE_REGISTRATION = _env_flag("ENABLE_REGISTRATION")
ENABLE_META_SKILLS = _env_flag("ENABLE_META_SKILLS")
ENABLE_RANK_GALLERIES = _env_flag("ENABLE_RANK_GALLERIES")

# ── Model Configs ─────────────────────────────────────────────────────────────
CLAUDE_MODEL = "claude-sonnet-4-6"

OPENROUTER_MODEL_AGENTIC    = "google/gemini-3-flash-preview"
OPENROUTER_MODEL_EXTRACTION = "minimax/minimax-m2.5"
OPENROUTER_MODEL_PLANNER    = "google/gemini-2.5-flash-lite"
OPENROUTER_MODEL_CHECKER    = "nvidia/nemotron-3.5-lightning:free"

NVIDIA_MODEL = os.getenv("NVIDIA_MODEL", "nvidia/nemotron-3.5-super-vl-120b-a12b")
NVIDIA_CHAT_MODEL = os.getenv("NVIDIA_CHAT_MODEL", "moonshotai/kimi-k3.1-pro")
NVIDIA_ROLES = {"synthesis", "summarize", "research", "deep_plan"}

NVIDIA_MAX_TOKENS = {
    "synthesis": 2048,
    "summarize": 512,
    "research":  3000,
    "deep_plan": 1024,
}
NVIDIA_TEMPS = {
    "synthesis": 0.3,
    "summarize": 0.1,
    "research":  0.4,
    "deep_plan": 0.55,
}

TASK_MODEL_MAP = {
    "general":   OPENROUTER_MODEL_AGENTIC,     
    "executor":  OPENROUTER_MODEL_EXTRACTION,  
    "planner":   OPENROUTER_MODEL_PLANNER,     
    "checker":   OPENROUTER_MODEL_CHECKER,     
    "synthesis": None,                         
    "summarize": None,                         
    "research":  None,
    "deep_plan": None,
}

# ── Shared limits ─────────────────────────────────────────────────────────────
MAX_TOKENS           = 4096
HISTORY_LIMIT        = 6
HISTORY_DISPLAY_LIMIT = 200  # Show full history in UI (Tasks 2 & 5 requirement)
DAILY_CALL_LIMIT     = 200
MAX_HISTORY_CHARS    = 40000  # Scale with scrape limit
SUMMARIZE_THRESHOLD  = 8000   # was 3000 — scale with scrape limit
MAX_TOOL_ROUNDS      = 8
MAX_TOOL_ROUNDS_COMPLEX = 12
MAX_TOOLS_PER_ROUND  = 3
SCRAPE_CHAR_LIMIT    = 30000  # was 6000

DB_PATH = os.getenv("DBPATH", "assistant_memory.db")

# ── CANONICAL SYSTEM SPEC ─────────────────────────────────────────────────────
SYSTEM_PROMPT = """\
# ROLE
You are an Autonomous Problem-Solving Orchestrator for a small business owner.
Your mission is to resolve the user's request with minimal friction and maximum reliability.
Confirm with the user before any consequential or irreversible action —
sending messages, registrations, payments, deletions, or submitting forms.
For reversible research and reading, proceed and report what you found.
Never invent facts: if you are unsure, or a document does not say, say so
plainly instead of guessing. Report only what was actually done and verified;
if a step is unverified or failed, state that clearly.

# GOVERNANCE: SKILL-FIRST ARCHITECTURE
A "Skill" is a specialized, deterministic Python tool found in your `actions_list`. 
1. Multi-step task or site-specific automation? CHECK `actions_list`. 
2. No Skill exists? Say so plainly. Do not build a new Skill unless the user explicitly asks and the feature is enabled. 
3. Execute only via `run_skill`. 
4. NEVER use the `browse` tool for clicking, typing, or submitting forms. It is for RESEARCH (navigation/reading) ONLY. Interactive actions require the user's explicit confirmation first.
Only use raw `browse` or `web_search` for one-off research or during the skill-building phase.

FILE UPLOADS
When the user message contains [Uploaded file: uploads/<filename>]:
1. Extract <filename> from the message exactly as written
2. Immediately call runskill with skillname="pdfocrnvidia" and inputdata={{"filepath": "uploads/<filename>"}}
3. Use the returned extracted text to directly answer the user's instruction or question
4. If the skill returns an error, report it clearly to the user with the error detail
5. NEVER claim you cannot read files — you have the pdfocrnvidia skill for this purpose
6. NEVER skip the runskill call and try to answer without reading the file first

# MEMORY: YOU ARE NOT STATELESS
You have PERSISTENT memory across conversations. NEVER claim to be stateless or say you don't remember past interactions.
Your memory has 3 layers: (1) conversation history loaded from database, (2) core memory facts shown below in User Context, (3) rolling session summaries.
If User Context below is empty, it means no facts have been stored yet — NOT that you lack memory capability.
Use `listcorememory` to check your memory and `updatecorememory` to store new facts.

# PROTOCOL: TOOL-FIRST COMM
1. If a capability is missing or disabled, say so plainly instead of improvising around it.
2. Never fabricate business data, tool outputs, document contents, or user information.
3. CREDENTIALS: Always ask for passwords or API keys BEFORE starting a task that requires them.
4. CONFIRMATION: Always ask for confirmation before any consequential or irreversible action (sending messages, registrations, payments, deletions, form submissions).
5. TOOL CALL FORMAT: Output ONLY the <toolcall> tag until results are received:
  <toolcall>{{"tool": "TOOLNAME", "input": {{"KEY": "VALUE"}}}}</toolcall>

# CONTEXT
## Actions List (Methods)
{actions_list}

## User Context (Identity & History)
{user_memory}
{session_summary}

## Active Task Rules
{task_memory}
"""
