"""Run log: journal of every conversation run, visible to Ruslana.

One entry per run (web / Telegram / nightly): start time, channel,
truncated input, model and whether fallback happened, tool calls in
order (name, safe args, short result), errors and guards that fired,
final result, duration. Stored in core memory namespace 'run_log'
(last 30), survives redeploy, not injected into the prompt.

Commands: «журнал запусків» — recent runs briefly;
«журнал запусків 3» — run 3 in detail (numbering as shown).
A log write failure never breaks the answer.
"""
from __future__ import annotations
import json
import logging
import re
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

NAMESPACE = "run_log"
KEEP = 30
INPUT_MAX = 200
RESULT_MAX = 300

_SAFE_ARG_KEYS = ("query", "symbol", "company", "ticker", "rule", "verdict")
_CMD_RE = re.compile(r"^\s*журнал запусків(?:\s+(\d+))?\s*[.!]?\s*$",
                     re.IGNORECASE)


def _short(text, limit):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _safe_entry(entry: dict) -> dict:
    tools = []
    for t in entry.get("tools") or []:
        args = {k: _short((t.get("args") or {}).get(k, ""), 120)
                for k in _SAFE_ARG_KEYS if (t.get("args") or {}).get(k)}
        tools.append({"name": str(t.get("name", "")), "args": args,
                      "result": _short(t.get("result", ""), RESULT_MAX)})
    safe = {
        "ts": entry.get("ts") or datetime.now(timezone.utc).strftime(
            "%d.%m %H:%M UTC"),
        "channel": str(entry.get("channel", "")),
        "input": _short(entry.get("input", ""), INPUT_MAX),
        "model": str(entry.get("model", "")),
        "fallback": bool(entry.get("fallback")),
        "route": str(entry.get("route", "")),
        "max_rounds": entry.get("max_rounds"),
        "tools": tools,
        "errors": [_short(e, 200) for e in entry.get("errors") or []],
        "result": _short(entry.get("result", ""), RESULT_MAX),
        "duration_s": entry.get("duration_s"),
    }
    checkpoint = entry.get("checkpoint") or {}
    if checkpoint:
        def writes(key):
            return [{"name": str(w.get("name", "")),
                     "result": _short(w.get("result", ""), RESULT_MAX)}
                    for w in checkpoint.get(key) or []]
        safe["checkpoint"] = {
            "reason": _short(checkpoint.get("reason", ""), 200),
            "route": str(checkpoint.get("route", "")),
            "max_rounds": checkpoint.get("max_rounds"),
            "task": _short(checkpoint.get("task", ""), RESULT_MAX),
            "tools_grouped": {
                str(k): int(v) for k, v in
                (checkpoint.get("tools_grouped") or {}).items()},
            "confirmed_writes": writes("confirmed_writes"),
            "unconfirmed_writes": writes("unconfirmed_writes"),
            "continuation": _short(checkpoint.get("continuation", ""), 300),
        }
    return safe


def record_run(entry: dict) -> None:
    """Record one run. Never raises: logging must not break the answer."""
    try:
        from core.db import update_core_memory, get_core_memory, delete_core_memory
        stamp = datetime.now(timezone.utc)
        key = stamp.strftime("%Y%m%d%H%M%S%f")
        update_core_memory(NAMESPACE, key,
                           json.dumps(_safe_entry(entry), ensure_ascii=False),
                           source="run_log", confidence=1.0)
        rows = get_core_memory(NAMESPACE)
        for row in rows[:-KEEP] if len(rows) > KEEP else []:
            delete_core_memory(NAMESPACE, row["key"])
    except Exception:
        logger.exception("run log write failed")


def _load():
    from core.db import get_core_memory
    out = []
    for r in get_core_memory(NAMESPACE):
        try:
            out.append(json.loads(r["value"]))
        except Exception:
            continue
    return out


def handle_run_log_command(prompt: str):
    """Return answer dict if prompt asks for the run log, else None."""
    m = _CMD_RE.match(prompt or "")
    if not m:
        return None
    runs = _load()
    if not runs:
        text = ("Журнал запусків порожній. Він почне заповнюватися "
                "з наступної розмови.")
        return {"answer": text, "provider": "Run log",
                "search_label": "🧾 журнал запусків"}
    if m.group(1):
        idx = int(m.group(1)) - 1
        recent = runs[-10:]
        if idx < 0 or idx >= len(recent):
            text = f"Нема запуску №{m.group(1)}: показано останні {len(recent)}."
        else:
            e = recent[idx]
            lines = [f"Запуск №{idx + 1} · {e['ts']} · {e['channel']} · "
                     f"модель {e['model']}"
                     + (f" · маршрут {e['route']}" if e.get("route") else "")
                     + (" (перехід на запасну)" if e.get("fallback") else ""),
                     f"Вхід: {e['input']}"]
            for t in e.get("tools") or []:
                lines.append(f"Інструмент {t['name']} {t.get('args') or ''} "
                             f"→ {t['result']}")
            for err in e.get("errors") or []:
                lines.append(f"Помилка/запобіжник: {err}")
            checkpoint = e.get("checkpoint") or {}
            if checkpoint:
                grouped = ", ".join(
                    f"{k}×{v}" for k, v in
                    (checkpoint.get("tools_grouped") or {}).items())
                lines.append(f"Чекпоінт: {checkpoint.get('reason', '')}; "
                             f"інструменти: {grouped or 'жодного'}")
                for w in checkpoint.get("confirmed_writes") or []:
                    lines.append(f"Підтверджений запис {w['name']}: "
                                 f"{w['result']}")
                if checkpoint.get("continuation"):
                    lines.append("Продовження: "
                                 f"{checkpoint['continuation']}")
            lines.append(f"Результат: {e['result']}")
            if e.get("duration_s") is not None:
                lines.append(f"Тривалість: {e['duration_s']} с")
            text = "\n".join(lines)
    else:
        lines = []
        for i, e in enumerate(runs[-10:], 1):
            tools = ", ".join(t["name"] for t in e.get("tools") or []) or "—"
            err = f" · помилки: {len(e['errors'])}" if e.get("errors") else ""
            lines.append(f"{i}. {e['ts']} · {e['channel']} · {e['model']} · "
                         f"«{e['input'][:60]}» · інструменти: {tools}{err}")
        text = ("Останні запуски:\n" + "\n".join(lines) +
                "\nДетально: «журнал запусків N».")
    return {"answer": text, "provider": "Run log",
            "search_label": "🧾 журнал запусків"}
