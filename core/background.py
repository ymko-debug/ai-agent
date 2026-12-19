"""Improvement review on demand (/improve), free NVIDIA model.

Chain in code (Anthropic pattern: defined task = code workflow with
gates, model only where judgment is needed):

0. Trigger: Ruslana presses /improve in Telegram (19.12.2026: the
   daily schedule is off, she does not want a report every day).
   NVIDIA is called only on that press, never on a schedule.
   The /background endpoint stays for a manual workflow_dispatch.
1. Fact gate, code only: compare run log / screening sheet / notes /
   skills / corrections with the marker of what was seen last time.
   Nothing new -> stop, no model call, no message. Silence is normal.
2. Code gates: duplicate tickers, empty source/date in new rows,
   repeated errors in new runs. Arithmetic, no model.
3. Judgment: only what is left goes to NVIDIA Nemotron (synthesis
   lane) in one request, max 3 proposals, NO write tools — the model
   physically cannot change anything, it returns text only.
3b. Repeat/plain gates, code only: a model proposal similar to one
   already on the shelf, to a note/skill/correction, or to a topic
   already closed in code is dropped, not resent in other words.
   A proposal must be one short paragraph in plain words; code,
   file/function names and jargon are dropped, not sent to Ruslana.
4. Code (not the model) stores proposals on the 'proposals' shelf,
   deduplicated, trimmed to the last 10.
5. The /improve reply lists NEW proposals, or honestly says there
   is nothing new / no proposals. Command «пропозиції» shows the
   shelf any time, routed by code.

Live conversation has priority for a scheduled/manual run: if a
conversation is running or was active <10 minutes ago, that run is
skipped and the marker does not move. /improve is Ruslana herself
asking, so it is not skipped. The marker also does not move when
NVIDIA fails, so the same new data is checked on the next press. Background's own
run-log entries are excluded from new-data detection, otherwise it
would trigger itself forever.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
from collections import Counter
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

MARKER_NAMESPACE = "background"
MARKER_KEY = "seen"
PROPOSALS_NAMESPACE = "proposals"
PROPOSALS_KEEP = 10
MAX_PROPOSALS = 3
TIME_BUDGET_S = 300
_CMD_RE = re.compile(r"^\s*пропозиції\s*[.!]?\s*$", re.IGNORECASE)


def _hash(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()[:16]


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^0-9a-zа-яіїєґ]+", " ",
                           (text or "").lower()).split())


# Topics already closed in code. A background proposal hitting two or
# more keywords of a closed topic is a repeat in other words and is
# dropped. Add a topic here when its fix ships, so the background
# stops proposing it (19.12.2026: cache/range proposals repeated
# after 830a567 had already closed them another way).
CLOSED_TOPICS = (
    {"title": "читання таблиці може показувати старий стан (кеш)",
     "keywords": ("кеш", "cache", "trust env", "no cache",
                  "застаріл", "проксі", "cdn", "читан")},
    {"title": "перевірка тільки відредагованого діапазону таблиці",
     "keywords": ("діапазон", "edit sheet", "read rows", "перевір",
                  "перечиту", "всю вкладку", "цілу вкладку")},
)

_STOPWORDS = {
    "і", "й", "та", "а", "але", "що", "це", "не", "на", "у", "в",
    "до", "з", "із", "за", "для", "як", "або", "чи", "вже", "треба",
    "варто", "може", "бути", "його", "її", "їх", "цей", "ця", "ці",
    "the", "and", "for", "with",
}

# Technical markers that must not reach Ruslana in a proposal.
_TECH_RE = re.compile(
    r"(`|_|\.py\b|\bapi\b|\bget\b|\bpost\b|cache-control|"
    r"trust_env|https?://|[a-z]+\.[a-z]+\()", re.IGNORECASE)

MAX_PROPOSAL_CHARS = 320


def _tokens(text: str) -> set:
    return {t for t in _norm(text).split()
            if len(t) > 2 and t not in _STOPWORDS}


def _similar(text: str, known: str) -> bool:
    """Same idea in other words: most significant words overlap."""
    a, b = _tokens(text), _tokens(known)
    if not a or not b:
        return False
    common = a & b
    return len(common) >= 3 and len(common) / min(len(a), len(b)) >= 0.6


def _is_repeat(text: str, known_texts) -> bool:
    norm = _norm(text)
    for topic in CLOSED_TOPICS:
        hits = sum(1 for kw in topic["keywords"] if kw in norm)
        if hits >= 2:
            return True
    return any(_similar(text, known) for known in known_texts if known)


def _plain_proposal(text: str):
    """One short paragraph in plain words, or None if the model
    wrote it in technical language. Dropping beats sending Ruslana
    text she has to decode; the prompt asks for plain words first."""
    text = " ".join((text or "").split())  # one paragraph
    text = re.sub(r"`[^`]*`", "", text).strip(" -•*")
    text = " ".join(text.split())
    if not text or _TECH_RE.search(text):
        return None
    if len(text) > MAX_PROPOSAL_CHARS:
        cut = text[:MAX_PROPOSAL_CHARS]
        end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
        if end < 30:
            return None
        text = cut[:end + 1]
    return text


def _filter_model_proposals(proposals, known_texts) -> list:
    """Plain, non-repeating model proposals only."""
    fresh = []
    for raw in proposals:
        text = _plain_proposal(raw)
        if text is None:
            continue
        if _is_repeat(text, list(known_texts) + fresh):
            continue
        fresh.append(text)
    return fresh


# ---------------------------------------------------------------- collect

def _collect() -> dict:
    """Read current data (read-only). Raises on unreadable sources."""
    from core.db import get_core_memory
    from core.sheet_results import read_rows

    runs = []
    for row in get_core_memory("run_log"):
        try:
            entry = json.loads(row["value"])
        except Exception:
            continue
        if entry.get("channel") == "background":
            continue  # own entries must not retrigger the background
        runs.append({"key": row["key"], "entry": entry})

    ok, sheet_text = read_rows()
    if not ok:
        raise RuntimeError(f"вкладка не читається: {sheet_text}")
    sheet_rows = []
    for line in (sheet_text or "").splitlines()[1:]:  # skip header
        # read_rows prefixes every line with its sheet row number
        # («рядок 15: …»); strip it so cells stay where they were.
        line = re.sub(r"^рядок \d+: ", "", line)
        if line == "(порожній)":
            continue
        cells = [c.strip() for c in line.split(" | ")]
        if any(cells):
            sheet_rows.append((cells + [""] * 9)[:9])

    shelves = {}
    for ns in ("notes", "skills", "corrections"):
        shelves[ns] = {r["key"]: r["value"] for r in get_core_memory(ns)}
    return {"runs": runs, "sheet_rows": sheet_rows, "shelves": shelves}


def _marker_of(data: dict) -> dict:
    return {
        "run_keys": [r["key"] for r in data["runs"]],
        "sheet_rows": [_hash(" | ".join(row)) for row in data["sheet_rows"]],
        "shelves": {ns: {k: _hash(v) for k, v in items.items()}
                    for ns, items in data["shelves"].items()},
    }


def _load_marker():
    from core.db import get_core_memory
    for row in get_core_memory(MARKER_NAMESPACE):
        if row.get("key") == MARKER_KEY:
            try:
                return json.loads(row["value"])
            except Exception:
                return None
    return None


def _save_marker(marker: dict) -> None:
    from core.db import update_core_memory
    update_core_memory(MARKER_NAMESPACE, MARKER_KEY,
                       json.dumps(marker, ensure_ascii=False),
                       source="background", confidence=1.0)
    update_core_memory(MARKER_NAMESPACE, "last_completed",
                       datetime.now(timezone.utc).isoformat(),
                       source="background", confidence=1.0)


def _new_parts(data: dict, marker) -> dict:
    marker = marker or {}
    seen_runs = set(marker.get("run_keys") or [])
    seen_rows = set(marker.get("sheet_rows") or [])
    seen_shelves = marker.get("shelves") or {}
    new_shelves = {}
    for ns, items in data["shelves"].items():
        seen = seen_shelves.get(ns) or {}
        new_shelves[ns] = {k: v for k, v in items.items()
                           if seen.get(k) != _hash(v)}
    return {
        "runs": [r for r in data["runs"] if r["key"] not in seen_runs],
        "sheet_rows": [row for row in data["sheet_rows"]
                       if _hash(" | ".join(row)) not in seen_rows],
        "shelves": new_shelves,
    }


def _has_new(new: dict) -> bool:
    return bool(new["runs"] or new["sheet_rows"]
                or any(new["shelves"].values()))


# ------------------------------------------------------------------- gates

def _gate_findings(data: dict, new: dict) -> list:
    """Obvious problems found by code, no model. Only where new data
    is involved, so old known issues do not repeat every day."""
    findings = []
    new_row_hashes = {_hash(" | ".join(r)) for r in new["sheet_rows"]}
    by_ticker = Counter()
    for row in data["sheet_rows"]:
        ticker = row[2].strip().upper()
        if ticker:
            by_ticker[ticker] += 1
    dup_tickers = sorted({
        row[2].strip().upper() for row in new["sheet_rows"]
        if row[2].strip() and by_ticker[row[2].strip().upper()] > 1})
    if dup_tickers:
        findings.append(
            "Дублікати у вкладці «Відсів агента» за тікером: "
            + ", ".join(f"{t} ×{by_ticker[t]}" for t in dup_tickers)
            + " — перевір і прибери зайве.")
    empty = [row[2].strip() or row[1].strip() for row in new["sheet_rows"]
             if not row[8].strip() or not row[0].strip()]
    if empty:
        findings.append(
            "Нові рядки вкладки без джерела або дати: "
            + ", ".join(empty) + ".")
    all_errors = Counter()
    for r in data["runs"]:
        for err in r["entry"].get("errors") or []:
            all_errors[_norm(err)] += 1
    repeated = []
    for r in new["runs"]:
        for err in r["entry"].get("errors") or []:
            if all_errors[_norm(err)] >= 2 and err not in repeated:
                repeated.append(err)
    for err in repeated:
        findings.append(
            f"Повторна помилка в журналі запусків "
            f"(×{all_errors[_norm(err)]}): {err} — урок варто "
            "підняти в код із тестом.")
    return findings


def _judgment_material(new: dict, findings: list) -> str:
    parts = []
    if findings:
        parts.append("Знайдено кодом:\n" + "\n".join("- " + f
                                                    for f in findings))
    for ns, label in (("notes", "Нові нотатки"), ("skills", "Нові скіли"),
                      ("corrections", "Нові поправки Руслани")):
        items = new["shelves"].get(ns) or {}
        if items:
            parts.append(label + ":\n" + "\n".join(
                f"- [{k}] {str(v)[:500]}" for k, v in list(items.items())[:10]))
    run_lines = []
    for r in new["runs"][-10:]:
        e = r["entry"]
        if e.get("errors") or e.get("fallback"):
            run_lines.append(
                f"- {e.get('ts')} {e.get('channel')} модель {e.get('model')}"
                + (" (запасна)" if e.get("fallback") else "")
                + f" помилки: {e.get('errors') or '—'}")
    if run_lines:
        parts.append("Нові запуски з помилками/запасною моделлю:\n"
                     + "\n".join(run_lines))
    return "\n\n".join(parts)


# --------------------------------------------------------------- proposals

def _load_proposals() -> list:
    from core.db import get_core_memory
    out = []
    for row in get_core_memory(PROPOSALS_NAMESPACE):
        try:
            item = json.loads(row["value"])
            out.append({"key": row["key"], "date": item.get("date", ""),
                        "text": item.get("text", "")})
        except Exception:
            continue
    return out


def _save_proposals(texts: list) -> None:
    from core.db import (delete_core_memory, get_core_memory,
                         update_core_memory)
    stamp = datetime.now(timezone.utc)
    for i, text in enumerate(texts):
        key = stamp.strftime("%Y%m%d%H%M%S%f") + f"-{i}"
        update_core_memory(
            PROPOSALS_NAMESPACE, key,
            json.dumps({"date": stamp.strftime("%d.%m.%Y"), "text": text},
                       ensure_ascii=False),
            source="background", confidence=1.0)
    rows = get_core_memory(PROPOSALS_NAMESPACE)
    for row in rows[:-PROPOSALS_KEEP] if len(rows) > PROPOSALS_KEEP else []:
        delete_core_memory(PROPOSALS_NAMESPACE, row["key"])


def handle_proposals_command(prompt: str):
    """«пропозиції» — shelf by code routing, model never called."""
    if not _CMD_RE.match(prompt or ""):
        return None
    try:
        proposals = _load_proposals()
    except Exception:
        logger.exception("proposals shelf unreadable")
        proposals = []
    if not proposals:
        text = "Полиця пропозицій фону порожня."
    else:
        lines = [f"{i}. ({p['date']}) {p['text']}"
                 for i, p in enumerate(proposals, 1)]
        text = ("Пропозиції фону, перевір:\n" + "\n".join(lines)
                + "\nСкажи, що впровадити, решта просто лежить.")
    return {"answer": text, "provider": "Background",
            "search_label": "🌙 пропозиції фону"}


# --------------------------------------------------------------------- run

def _log(result: str, errors=None, trigger: str = "background") -> None:
    try:
        from core.run_log import record_run
        record_run({"channel": "background", "input": ("/improve" if trigger == "improve"
                    else "денний фоновий перегляд"),
                    "model": "NVIDIA/Nemotron", "fallback": False,
                    "tools": [], "errors": errors or [], "result": result,
                    "duration_s": None})
    except Exception:
        logger.exception("background run log failed")


def _ask_model(material: str) -> list:
    """One synthesis request, no tools. Raises on failure/empty."""
    from core.llm import route_llm
    answer, _ = route_llm([
        {"role": "system", "content":
         "Ти агент Руслани. Руслана сама натиснула /improve. Нижче — "
         "тільки нове "
         "з минулої перевірки і те, що код уже знайшов сам. Подумай, "
         "чи повторюється одна помилка, чи суперечать нотатки одна "
         "одній або поправкам. Дай щонайбільше 3 конкретні пропозиції "
         "українською, кожна окремим рядком, що починається з «- ». "
         "Кожна пропозиція — один короткий абзац простими словами, "
         "щонайбільше два речення: що зробити і навіщо. Без технічних "
         "термінів, назв файлів, функцій і коду; техніку Руслана "
         "питає окремо, коли захоче. Не повторюй те, що вже закрито "
         "або вже лежить на полиці пропозицій, навіть іншими словами. "
         "Цифри тільки з наведеного, з датами. Якщо судити нема про що "
         "і пропозицій нема, відповідай рівно: все чисто."},
        {"role": "user", "content": material},
    ], task_type="synthesis")
    answer = (answer or "").strip()
    if not answer or answer.upper() == "EMPTY":
        raise RuntimeError("порожня відповідь NVIDIA")
    if _norm(answer) == _norm("все чисто"):
        return []
    proposals = []
    for line in answer.splitlines():
        line = re.sub(r"^\s*(?:[-•*]|\d+[.)])\s*", "", line).strip()
        if line:
            proposals.append(line)
    return proposals[:MAX_PROPOSALS]


def run_background(trigger: str = "background") -> dict:
    """trigger="improve": Ruslana pressed /improve — answer her
    directly (no separate Telegram send), never skip for a live
    conversation, and say honestly when there is nothing new.
    Any other trigger keeps the old scheduled behaviour."""
    on_demand = trigger == "improve"
    t0 = time.perf_counter()
    from core.signals import conversation_busy
    if not on_demand and conversation_busy():
        logger.info("background skipped: live conversation priority")
        return {"sent": False, "skipped": True,
                "text": "Фон пропущено: жива розмова має пріоритет."}
    try:
        data = _collect()
        marker = _load_marker()
    except Exception as e:
        logger.exception("background collect failed")
        _log("Фон: дані не прочиталися, перевірку відкладено.", [str(e)],
             trigger)
        return {"sent": False, "skipped": True,
                "text": ("Не змогла прочитати дані, перевірку "
                         "відкладено. Спробуй /improve ще раз пізніше."
                         if on_demand else
                         "Фон: дані не прочиталися, маркер не рухався.")}
    new = _new_parts(data, marker)
    if not _has_new(new):
        _log("Фон: нових даних нема, перевірки нема.", trigger=trigger)
        return {"sent": False, "skipped": False, "proposals": [],
                "text": ("Нічого нового з минулої перевірки нема, "
                         "пропозицій теж нема."
                         if on_demand else
                         "Фон: нових даних нема, тиша.")}
    findings = _gate_findings(data, new)
    material = _judgment_material(new, findings)
    # What must not be proposed again: shelf, notes/skills/corrections
    # (the journal of lessons), and topics closed in code.
    known_texts = [p["text"] for p in _load_proposals()]
    for items in data["shelves"].values():
        known_texts.extend(str(v) for v in items.values())
    if material:
        closed = [t["title"] for t in CLOSED_TOPICS]
        material += ("\n\nВже закрито, не пропонувати знову:\n"
                     + "\n".join("- " + t for t in closed))
        if known_texts:
            material += ("\n\nВже є в нотатках/на полиці, не повторювати:\n"
                         + "\n".join("- " + str(t)[:200]
                                     for t in known_texts[:10]))
    model_proposals = []
    if material:
        if time.perf_counter() - t0 > TIME_BUDGET_S:
            _log("Фон: часовий бюджет вичерпано до виклику моделі.",
                 trigger=trigger)
            return {"sent": False, "skipped": True,
                    "text": ("Забагато матеріалу для однієї перевірки, "
                             "спробуй /improve ще раз."
                             if on_demand else
                             "Фон: часовий бюджет, маркер не рухався.")}
        try:
            model_proposals = _ask_model(material)
        except Exception as e:
            logger.exception("background NVIDIA failed")
            _log("Фон: NVIDIA не відповіла, перевірку відкладено.",
                 [str(e)], trigger)
            return {"sent": False, "skipped": True,
                    "text": ("Модель зараз не відповіла, перевірку "
                             "відкладено. Натисни /improve пізніше, "
                             "нове не загубиться."
                             if on_demand else
                             "Фон: NVIDIA не відповіла, тиша, "
                             "маркер не рухався.")}
    # Code gates: repeats of closed/known topics and technical
    # language never reach the shelf or Ruslana.
    model_proposals = _filter_model_proposals(model_proposals,
                                              known_texts)
    existing = {_norm(p["text"]) for p in _load_proposals()}
    fresh = []
    for text in findings + model_proposals:
        text = " ".join(text.split())  # one paragraph
        if _norm(text) not in existing and _norm(text) not in {
                _norm(f) for f in fresh}:
            fresh.append(text)
    sent = False
    if fresh:
        chat_id = ("" if on_demand else
                   os.getenv("TELEGRAM_ALLOWED_USER_IDS", "")
                   .split(",")[0].strip())
        if chat_id:
            text = (f"Фон: {len(fresh)} пропозицій, перевір:\n"
                    + "\n".join("• " + f for f in fresh)
                    + "\nПолиця будь-коли: команда «пропозиції».")
            try:
                from telegram_bot import send_message
                send_message(int(chat_id), text)
                sent = True
            except Exception as e:
                logger.exception("background telegram send failed")
                _log("Фон: повідомлення не пішло, перевірку відкладено.",
                     [str(e)], trigger)
                return {"sent": False, "skipped": True,
                        "text": "Фон: Telegram не прийняв, "
                                "маркер не рухався."}
        _save_proposals(fresh)
    _save_marker(_marker_of(data))
    _log(f"Фон: перевірено нове, нових пропозицій {len(fresh)}.",
         trigger=trigger)
    if on_demand:
        text = (f"Що можна вдосконалити ({len(fresh)}):\n"
                + "\n".join("• " + f for f in fresh)
                + "\nСкажи, що впровадити, решта просто лежить "
                  "на полиці «пропозиції»."
                if fresh else
                "Перевірила нове, пропозицій нема — все чисто.")
    else:
        text = (f"Фон: нових пропозицій {len(fresh)}."
                if fresh else "Фон: нове перевірено, пропозицій нема.")
    return {"sent": sent, "skipped": False, "proposals": fresh,
            "text": text}
