"""Runner: the single conversation path (web, Telegram, nightly).

One loop for every model lane: GLM primary, Kimi fallback — and the
fallback also gets tools, not text only. Guards in code, not in hope:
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
# edit, re-read, report) hit it on 2026-12-17. 12 with a no-progress
# stop below: identical consecutive tool rounds end the run early.
MAX_ROUNDS = 12
MAX_IDENTICAL_ROUNDS = 3

_WRITE_TOOLS = {"record_screening_result", "record_ncav_candidate",
                "edit_sheet", "move_ncav_block", "delete_memory",
                "write_note", "write_skill", "add_correction"}
_CLAIM_RE = re.compile(
    r"(записал[аи]|записано|записав|видалил[аи]|видалено|пересунул[аи]|"
    r"пересунуто|оновил[аи] таблиц|готово, записано)", re.IGNORECASE)
_FAILED_MARKERS = ("НЕ підтвердився", "не вдалося", "не вдався", "захищена",
                   "цілком видаляти не можна", "Не записую")


def _client_for(lane: dict):
    from openai import OpenAI
    return OpenAI(base_url=lane["base_url"], api_key=lane["api_key"],
                  timeout=90)


def default_lanes() -> list:
    from core.config import (OPENROUTER_API_KEY, OPENROUTER_MODEL_AGENTIC,
                             NVIDIA_API_KEY, NVIDIA_CHAT_MODEL)
    lanes = []
    if OPENROUTER_API_KEY:
        lanes.append({"label": f"OpenRouter/{OPENROUTER_MODEL_AGENTIC.split('/')[-1]}",
                      "model": OPENROUTER_MODEL_AGENTIC,
                      "base_url": "https://openrouter.ai/api/v1",
                      "api_key": OPENROUTER_API_KEY})
    if NVIDIA_API_KEY:
        lanes.append({"label": "NVIDIA/Kimi", "model": NVIDIA_CHAT_MODEL,
                      "base_url": "https://integrate.api.nvidia.com/v1",
                      "api_key": NVIDIA_API_KEY})
    return lanes


def _claim_is_false(answer: str, events: list) -> bool:
    if not _CLAIM_RE.search(answer or ""):
        return False
    writes = [e for e in events if e["name"] in _WRITE_TOOLS]
    if not writes:
        return True
    return all(any(m in e["result"] for m in _FAILED_MARKERS)
               for e in writes)


def _run_lane(messages, lane, max_rounds, events, errors):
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
        done = ", ".join(e["name"] for e in events) or "жодного"
        errors.append(f"ліміт повторів: {names} без прогресу")
        return (f"Досягнуто ліміт повторів: той самий виклик ({names}) "
                f"{MAX_IDENTICAL_ROUNDS} рази поспіль без прогресу, "
                f"зупинився. Встиг виконати: {done}. "
                "Скажи, що продовжити інакше.")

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
                result = ct._run(tc.function.name, args)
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
    done = ", ".join(e["name"] for e in events) or "жодного"
    errors.append(f"ліміт кроків {max_rounds} досягнуто")
    return (f"Досягнуто ліміт кроків ({max_rounds} раундів інструментів), "
            f"зупинився. Встиг виконати: {done}. "
            "Фінальної відповіді модель не дала — скажи, що продовжити.")


def run_conversation(messages, lanes=None, channel="web",
                     max_rounds=MAX_ROUNDS):
    """Returns (answer, provider_label). Never returns emptiness."""
    lanes = lanes if lanes is not None else default_lanes()
    events, errors = [], []
    t0 = time.perf_counter()
    answer, provider, fallback = None, "Error", False
    for i, lane in enumerate(lanes):
        try:
            answer = _run_lane(messages, lane, max_rounds, events, errors)
            provider = lane["label"]
            fallback = i > 0
            break
        except Exception as e:
            logger.warning("runner lane %s failed: %s", lane["label"], e)
            errors.append(f"{lane['label']}: {e}")
    if answer is None:
        answer = ("Моделі не відповіли (основна і запасна). "
                  "Спробуй, будь ласка, ще раз за хвилину.")
    user_input = ""
    for m in reversed(messages):
        if m.get("role") == "user":
            user_input = m.get("content", "") or ""
            break
    record_run({"channel": channel, "input": user_input,
                "model": provider, "fallback": fallback,
                "tools": events, "errors": errors, "result": answer,
                "duration_s": round(time.perf_counter() - t0, 1)})
    return answer, provider
