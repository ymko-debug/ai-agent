# scripts/fix_traces.py — run once from project root
import json, re, pathlib

src = pathlib.Path("logs/llm_traces.jsonl")
if not src.exists():
    print("No trace file found"); exit()

print(f"Repairing {src}...")
raw = src.read_bytes()

# Step 1: decode with error replacement to find the actual encoding
decoded = raw.decode("utf-8", errors="replace")

# Step 2: split on concatenated JSON objects (no newlines in old file)
# Each record starts with {"ts": or {"timestamp": or similar JSON pattern
records = re.split(r'(?<=\})\s*(?=\{)', decoded)

fixed = []
for rec in records:
    rec = rec.strip()
    if not rec:
        continue
    try:
        obj = json.loads(rec)
        # Decode any unicode escapes that were written as \uXXXX (default ensure_ascii=True)
        re_encoded = json.dumps(obj, ensure_ascii=False)
        fixed.append(re_encoded)
    except json.JSONDecodeError:
        # Try to fix partial or mangled records if possible
        pass  

# Step 3: write back as proper JSONL
out = pathlib.Path("logs/llm_traces_fixed.jsonl")
out.write_text("\n".join(fixed) + "\n", encoding="utf-8")
print(f"Recovered {len(fixed)} records → {out}")
