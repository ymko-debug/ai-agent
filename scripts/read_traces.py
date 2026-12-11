# scripts/read_traces.py — quick CLI viewer
import json, sys, pathlib
from datetime import datetime

path = pathlib.Path("logs/llm_traces.jsonl")
if not path.exists():
    print("No trace file found"); exit()

try:
    lines = [l for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
except Exception as e:
    print(f"Error reading file (likely garbled, run scripts/fix_traces.py first): {e}")
    exit()

task_filter = sys.argv[1] if len(sys.argv) > 1 else None  # e.g. python read_traces.py checker

print(f"--- Showing last 50 entries {'(filtered by task: ' + task_filter + ')' if task_filter else ''} ---")

for line in lines[-50:]:   # last 50 entries
    try:
        r = json.loads(line)
        # Handle both old ("task_type") and new ("task") schema
        task = r.get("task") or r.get("task_type", "unknown")
        if task_filter and task != task_filter:
            continue
        
        provider = r.get("provider", "unknown")
        ts = r.get("ts") or r.get("timestamp", "unknown")
        msgs = r.get("msgs") or r.get("messages", [])
        resp = r.get("resp") or r.get("response", "")
        
        user_msgs = [m["content"][:80] for m in msgs if m["role"] == "user"]
        
        print(f"[{ts}] {task:12s} | {provider:30s}")
        print(f"  IN:  {user_msgs[-1] if user_msgs else '—'}")
        print(f"  OUT: {str(resp)[:120]}")
        print("-" * 40)
    except Exception as e:
        # print(f"  [Parse error on line: {e}]")
        pass
