"""Runner: the single conversation path (web, Telegram, nightly).

One loop for every model lane, routed by task type in code (Ruslana,
2026-12-17): fast chat and quick one-tool actions go to GLM Flash
(Kimi fallback); analytical work — sheet checks for duplicates and
order, company разбор with a conclusion, comparisons, thesis checks,
run-log error analysis, improvement proposals, document synthesis —
goes to GLM first (proven live author 2 Jan 2027), Nemotron
second (fails empty fast, cheap fallback), Kimi last at 60s only
(Kimi timed out 3/3 as primary, 31 Dec-2 Jan). A long
analysis is acceptable, a wrong one is not. The fallback also gets
tools, not text only. Guards in code, not in hope:
empty answer = failure and lane switch; printed tool calls executed
for real once, markup never shown; a claim of a write without a
confirming tool result is rewritten by fact; explicit step limit
stops with an honest report. Every run is written to the run log
(«журнал запусків»). If all lanes fail, Ruslana gets an honest
"моделі не відповіли", never emptiness.
"""
from __future__ import annotations
import json
import logging
import re
import time

logger = logging.getLogger(__name__)

from core.run_log import record_run

# OpenAI Agents SDK default is 10 turns; their guidance for task
# agents is 8-15. 6 was below that and real tasks (read sheet, check,
# edit, re-read, report) hit it on 2026-12-17. Fast chat keeps 12.
# Analytical batch work (many companies: financials, search, write,
# re-read, report) hit 12 on 2026-12-21 while still making progress,
# so it gets 30. The no-progress stop below still ends identical
# consecutive tool rounds early in both cases.
MAX_ROUNDS_FAST = 12
MAX_ROUNDS_ANALYTICAL = 30
MAX_ROUNDS = MAX_ROUNDS_FAST  # compatibility for existing imports
MAX_IDENTICAL_ROUNDS = 3

# One registry, in chat_tools beside TOOLS — never a second copy here.
from core.chat_tools import WRITE_TOOLS as _WRITE_TOOLS
_CLAIM_RE = re.compile(
    r"(записал[аи]|записано|записав|видалил[аи]|видалено|пересунул[аи]|"
    r"пересунуто|оновил[аи] таблиц|готово, записано)", re.IGNORECASE)
_FAILED_MARKERS = ("НЕ підтвердився", "не вдалося", "не вдався", "захищена",
                   "цілком видаляти не можна", "Не записую")


def _client_for(lane: dict):
    from openai import OpenAI
    # max_retries=0: a lane timeout must fall through to the next
    # lane, not retry the same slow model twice more (31 Dec 2026).
    return OpenAI(base_url=lane["base_url"], api_key=lane["api_key"],
                  timeout=lane.get("timeout", 90), max_retries=0)


# ── Routing by task type: rules in code, no classifier model ────────
# Commands are routed by code before the runner anyway; if one reaches
# here it stays fast. Bare «пропозиції» / «журнал запусків» are
# commands, «підготуй пропозиції покращень» is analysis.
_COMMAND_RE = re.compile(
    r"^\s*(/\w+|відсів:|поправка:|"
    r"журнал( поправок| інструментів| запусків)?\s*\d*\s*[.!]?|"
    r"пропозиції\s*[.!]?|ціни\s*[?!.]?)\s*$", re.IGNORECASE)
_FAST_RE = re.compile(
    r"\b(швидко|коротко відповідай|одним словом|одним рядком)\b",
    re.IGNORECASE)
_ANALYTICAL_RE = re.compile(
    r"(аналіз|проаналіз|розбір|розбери|порівня|зістав|"
    r"дублікат|перевір[^.]{0,60}(таблиц|вкладк|журнал|тез|порядок)|"
    r"порядок у (таблиц|вкладц)|справдж[^.]{0,40}тез|тез[^.]{0,40}справдж|"
    r"чи жива теза|пропозиц[^.]{0,40}покращ|покращ[^.]{0,40}пропозиц|"
    r"що покращити|як покращити|синтез|підсумуй|"
    r"підсумок (документ|текст|звіт)|висновок про компан|оціни компан|"
    r"чи варто купувати|повторн[^.]{0,40}помил|помил[^.]{0,40}журнал|"
    r"глибоко|детально|ретельно|ґрунтовно|"
    # Batch sheet work and checkpoint continuation are multi-step
    # analysis even when the instruction is short (21 Dec batch hit
    # the fast limit while progressing through 11 companies).
    r"парті(єю|ями)|заповн[^.]{0,60}(пропуск|вкладк|таблиц|рядк)|"
    r"чекпоінт|для кожн(ої|ого) компан|"
    r"analy[sz]e|compare|comparison|duplicates|"
    # Research/sector/market questions need the 30-round budget even
    # when short (30 Dec 2026 semiconductor sector question ran fast).
    r"дослід|сектор|галуз|ринк|частк[аи] ринку|market share|sector|industry|research)",
    re.IGNORECASE)
# A long task description is usually multi-step analysis, not chat.
LONG_TASK_CHARS = 800


def classify_task(text: str) -> str:
    """'fast' or 'analytical'. Rules only; a wrong guess costs speed
    or depth, never the answer — every lane has a fallback."""
    text = (text or "").strip()
    if not text or _COMMAND_RE.match(text) or _FAST_RE.search(text):
        return "fast"
    if _ANALYTICAL_RE.search(text) or len(text) >= LONG_TASK_CHARS:
        return "analytical"
    return "fast"


def lanes_for(task_type: str) -> list:
    from core.config import (OPENROUTER_API_KEY, OPENROUTER_MODEL_AGENTIC,
                             NVIDIA_API_KEY, NVIDIA_KIMI_MODEL,
                             NVIDIA_MODEL)
    glm = ({"label": f"OpenRouter/{OPENROUTER_MODEL_AGENTIC.split('/')[-1]}",
            "kind": "glm", "model": OPENROUTER_MODEL_AGENTIC,
            "base_url": "https://openrouter.ai/api/v1",
            "api_key": OPENROUTER_API_KEY,
            "timeout": 180 if task_type == "analytical" else 90}
           if OPENROUTER_API_KEY else None)
    nemotron = ({"label": "NVIDIA/Nemotron", "kind": "nemotron",
                 "model": NVIDIA_MODEL,
                 "base_url": "https://integrate.api.nvidia.com/v1",
                 "api_key": NVIDIA_API_KEY, "timeout": 180}
                if NVIDIA_API_KEY else None)
    kimi = ({"label": "NVIDIA/Kimi", "kind": "kimi",
             "model": NVIDIA_KIMI_MODEL,
             "base_url": "https://integrate.api.nvidia.com/v1",
             "api_key": NVIDIA_API_KEY,
             # Last resort only, 60s: as primary Kimi burned a dead
             # 180s on every analytical task before fallback started.
             "timeout": 60}
            if NVIDIA_API_KEY else None)
    # Analytical: GLM first (only lane proven to author a good
    # analytical answer live), Nemotron second (empty-fast failure
    # makes it a cheap fallback), Kimi 60s last. Fast: same order;
    # Kimi is never primary anywhere.
    order = [glm, nemotron, kimi]
    return [lane for lane in order if lane]


def default_lanes() -> list:
    return lanes_for("fast")


def max_rounds_for(task_type: str) -> int:
    return (MAX_ROUNDS_ANALYTICAL if task_type == "analytical"
            else MAX_ROUNDS_FAST)


_CONTINUATION = (
    "Продовжуй з чекпоінта: спочатку перечитай поточний стан, звір уже "
    "виконане, не повторюй підтверджені записи, заверши решту "
    "початкової задачі й дай фінальний звіт.")
_WRITE_FAILED_MARKERS = (
    "не підтверд", "не вдал", "не вдав", "помилк", "error",
    "захищена", "нічого не видалено", "не записую",
    "цілком видаляти не можна")


def _short(text, limit=160):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _checkpoint(events, max_rounds, reason, task_type, user_input):
    """Concrete progress at a guard stop, from tool facts only.

    The model gave no final answer, so nothing here claims the task
    is done or guesses what remains beyond that fact.
    """
    counts = {}
    for e in events:
        counts[e["name"]] = counts.get(e["name"], 0) + 1
    grouped = ", ".join(f"{name}×{n}" for name, n in counts.items())
    confirmed, unconfirmed = [], []
    for e in events:
        if e["name"] not in _WRITE_TOOLS:
            continue
        result = str(e.get("result") or "")
        item = {"name": e["name"], "result": _short(result)}
        if result and not any(m in result.lower()
                              for m in _WRITE_FAILED_MARKERS):
            confirmed.append(item)
        else:
            unconfirmed.append(item)
    checkpoint = {
        "reason": reason,
        "route": task_type,
        "max_rounds": max_rounds,
        "task": _short(user_input, 300),
        "tools_grouped": counts,
        "confirmed_writes": confirmed,
        "unconfirmed_writes": unconfirmed,
        "continuation": _CONTINUATION,
    }
    lines = [
        f"Досягнуто {reason} ({max_rounds} раундів інструментів), "
        "зупинився. Фінальної відповіді модель не дала, задача не "
        "вважається завершеною.",
        f"Чекпоінт. Виконано інструментів: {grouped or 'жодного'}.",
    ]
    if confirmed:
        lines.append("Підтверджені результатами інструментів записи: "
                     + "; ".join(f"{w['name']}: {w['result']}"
                                 for w in confirmed[:5]) + ".")
    else:
        lines.append("Підтверджених записів інструментами немає.")
    if unconfirmed:
        lines.append("Непідтверджені або невдалі записи: "
                     + "; ".join(f"{w['name']}: {w['result'] or 'без результату'}"
                                 for w in unconfirmed[:5]) + ".")
    lines.append("Що лишилося: невідомо з фактів інструментів, крім "
                 "відсутності фінального звіту; поточний стан треба "
                 "перечитати перед продовженням.")
    lines.append(f"Щоб продовжити, надішли: «{_CONTINUATION}»")
    return checkpoint, "\n".join(lines)


def _claim_is_false(answer: str, events: list) -> bool:
    if not _CLAIM_RE.search(answer or ""):
        return False
    writes = [e for e in events if e["name"] in _WRITE_TOOLS]
    if not writes:
        return True
    return all(any(m in e["result"] for m in _FAILED_MARKERS)
               for e in writes)


def _run_lane(messages, lane, max_rounds, events, errors,
              task_type="fast", user_input="", checkpoint_state=None):
    from core.chat_tools import (TOOLS, _extra_body, _require_answer,
                                 execute_text_tool_calls_detailed)
    import core.chat_tools as ct
    client = _client_for(lane)
    msgs = list(messages)
    last_signature = None
    identical_rounds = 0

    def _repeat_stop(signature, names):
        nonlocal last_signature, identical_rounds
        if signature == last_signature:
            identical_rounds += 1
        else:
            last_signature = signature
            identical_rounds = 1
        if identical_rounds < MAX_IDENTICAL_ROUNDS:
            return None
        errors.append(f"ліміт повторів: {names} без прогресу")
        checkpoint, message = _checkpoint(
            events, max_rounds,
            f"ліміт повторів: той самий виклик ({names}) "
            f"{MAX_IDENTICAL_ROUNDS} рази поспіль без прогресу",
            task_type, user_input)
        if checkpoint_state is not None:
            checkpoint_state.update(checkpoint)
        return message

    for _ in range(max_rounds):
        resp = client.chat.completions.create(
            model=lane["model"], messages=msgs, tools=TOOLS,
            extra_body=_extra_body(lane["model"]))
        msg = resp.choices[0].message
        if msg.tool_calls:
            signature = tuple(
                (tc.function.name, tc.function.arguments or "{}")
                for tc in msg.tool_calls)
            stop = _repeat_stop(
                signature,
                ", ".join(tc.function.name for tc in msg.tool_calls))
            if stop:
                return stop
            msgs.append(msg.model_dump(exclude_none=True))
            for tc in msg.tool_calls:
                try:
                    args = json.loads(tc.function.arguments or "{}")
                except json.JSONDecodeError:
                    args = {}
                logger.info("runner tool start lane=%s tool=%s",
                            lane["label"], tc.function.name)
                _tt = time.perf_counter()
                try:
                    result = ct._run(tc.function.name, args)
                except Exception:
                    logger.exception(
                        "runner tool FAILED lane=%s tool=%s after %.1fs "
                        "(something went wrong in the tool)",
                        lane["label"], tc.function.name,
                        time.perf_counter() - _tt)
                    raise
                logger.info("runner tool done lane=%s tool=%s %.1fs "
                            "result_chars=%d", lane["label"],
                            tc.function.name, time.perf_counter() - _tt,
                            len(str(result or "")))
                events.append({"name": tc.function.name, "args": args,
                               "result": result})
                msgs.append({"role": "tool", "tool_call_id": tc.id,
                             "content": result})
            continue
        raw = msg.content or ""
        if "<tool_call>" in raw or "<toolcall>" in raw:
            stop = _repeat_stop(("text", raw.strip()), "текстовий виклик")
            if stop:
                return stop
        clean, executed = execute_text_tool_calls_detailed(raw)
        if executed:
            for name, args, result in executed:
                logger.info("runner tool done lane=%s tool=%s "
                            "(text call) result_chars=%d",
                            lane["label"], name, len(str(result or "")))
                events.append({"name": name, "args": args, "result": result})
            msgs.append({"role": "assistant", "content": clean or "Виконую."})
            facts = "; ".join(f"{n}: {r}" for n, _, r in executed)
            msgs.append({"role": "user", "content":
                         f"Система виконала твої текстові виклики. Факт: {facts}. "
                         "Дай фінальну відповідь простою мовою тільки за фактом."})
            continue
        answer = _require_answer(clean)
        if _claim_is_false(answer, events):
            errors.append("запобіжник: твердження про запис без підтвердження")
            msgs.append({"role": "assistant", "content": answer})
            msgs.append({"role": "user", "content":
                         "Система: ти стверджуєш запис/видалення, але жоден "
                         "інструмент цього не підтвердив. Перепиши чесно за "
                         "фактом: що реально зроблено, а що ні."})
            resp = client.chat.completions.create(
                model=lane["model"], messages=msgs, tools=TOOLS,
                extra_body=_extra_body(lane["model"]))
            answer = _require_answer(
                execute_text_tool_calls_detailed(
                    resp.choices[0].message.content or "")[0])
            if _claim_is_false(answer, events):
                return ("Чесно: запис не підтвердився інструментом, "
                        "тому не стверджую, що він зроблений. Спробуй ще раз.")
        return answer
    errors.append(f"ліміт кроків {max_rounds} досягнуто")
    checkpoint, message = _checkpoint(
        events, max_rounds, "ліміт кроків", task_type, user_input)
    if checkpoint_state is not None:
        checkpoint_state.update(checkpoint)
    return message


def run_conversation(messages, lanes=None, channel="web",
                     max_rounds=None, task_type=None):
    """Returns (answer, provider_label). Never returns emptiness.

    Routing: task_type is classified from the last user message by
    code rules unless given. Explicit lanes (tests, callers) keep
    their order; classification still runs for the run log. The
    round limit follows the route unless explicitly given: fast 12,
    analytical 30."""
    user_input = ""
    for m in reversed(messages):
        if m.get("role") == "user":
            user_input = m.get("content", "") or ""
            break
    if task_type is None:
        task_type = classify_task(user_input)
    if max_rounds is None:
        max_rounds = max_rounds_for(task_type)
    lanes = lanes if lanes is not None else lanes_for(task_type)
    events, errors, checkpoint = [], [], {}
    t0 = time.perf_counter()
    answer, provider, fallback = None, "Error", False
    for i, lane in enumerate(lanes):
        logger.info("runner lane start route=%s lane=%s model=%s "
                    "timeout=%ss max_rounds=%d attempt=%d/%d",
                    task_type, lane["label"], lane.get("model"),
                    lane.get("timeout", 90), max_rounds, i + 1, len(lanes))
        _lt = time.perf_counter()
        try:
            answer = _run_lane(messages, lane, max_rounds, events, errors,
                               task_type=task_type, user_input=user_input,
                               checkpoint_state=checkpoint)
            provider = lane["label"]
            fallback = i > 0
            logger.info("runner lane done lane=%s %.1fs tools=%d "
                        "answer_chars=%d fallback=%s", lane["label"],
                        time.perf_counter() - _lt, len(events),
                        len(answer or ""), fallback)
            break
        except Exception as e:
            logger.warning("runner lane %s FAILED after %.1fs: %s: %s "
                           "(something went wrong; trying next lane)",
                           lane["label"], time.perf_counter() - _lt,
                           type(e).__name__, e)
            errors.append(f"{lane['label']}: {e}")
    if answer is None:
        logger.error("runner ALL LANES FAILED route=%s lanes=%s "
                     "errors=%s (something went wrong; user told "
                     "models did not answer)", task_type,
                     [l["label"] for l in lanes], errors)
        answer = ("Моделі не відповіли (основна і запасна). "
                  "Спробуй, будь ласка, ще раз за хвилину.")
    entry = {"channel": channel, "input": user_input,
             "model": provider, "fallback": fallback,
             "route": task_type, "max_rounds": max_rounds,
             "tools": events, "errors": errors, "result": answer,
             "duration_s": round(time.perf_counter() - t0, 1)}
    if checkpoint:
        entry["checkpoint"] = checkpoint
    record_run(entry)
    logger.info("runner completion route=%s provider=%s fallback=%s "
                "duration=%.1fs tools=%d errors=%d", task_type,
                provider, fallback, entry["duration_s"], len(events),
                len(errors))
    return answer, provider
