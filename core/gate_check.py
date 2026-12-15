"""Gate-check ("відсів") command: Buffett-style first screening of up to 10 companies.

Usage in chat (webchat / Telegram / WhatsApp — shared handler):
    відсів: Lululemon (LULU), Adobe (ADBE), Novo Nordisk (NVO)

Flow: parse the list, run one web search per company (Tavily, if configured),
then one LLM call (existing "general" routing = Kimi chat) with Ruslana's
screening rules. No buy recommendations — screening only.
"""
from __future__ import annotations

import logging
import re
import time
from datetime import date

logger = logging.getLogger(__name__)

MAX_COMPANIES = 10

_TRIGGER_RE = re.compile(r"^\s*відсів\b\s*[:\-—]?\s*", re.IGNORECASE)

USAGE = (
    "Команда «відсів» — первинний аналіз компаній за методом Баффета.\n"
    "Напиши так: відсів: Назва (ТІКЕР), Назва (ТІКЕР) — до 10 компаній.\n"
    "Наприклад: відсів: Lululemon (LULU), Adobe (ADBE), Novo Nordisk (NVO)"
)

SCREENING_RULES = """Ти робиш первинний аналіз компаній за методом Баффета. Це тільки відсів, не рекомендація купувати.

Для кожної компанії дай короткий блок:
1. Ціна акції й дата ціни; на скільки відсотків нижче річного (52-тижневого) максимуму.
2. Чи були збиткові роки за останні 5 років. Якщо так — які саме.
3. Ціна до прибутку (P/E) — окремою підписаною цифрою, не змішуй з іншими мірками (P/B тощо — тільки окремо і підписано).
4. Дивідендна дохідність.
5. Борг: чистий борг відносно річного операційного прибутку.
6. Головний продукт і його частка виручки.
7. Де біда: зовні бізнесу (ринок, цикл, конкуренція) чи всередині (клієнти купують менше, помилки керівництва).
8. Вердикт: проходить / спостерігати / відмова.

Правила:
- Збиткові компанії — відмова.
- Кожну цифру бери тільки з наданих результатів пошуку і пиши джерело поруч (назва сайту або URL). Не вигадуй цифри.
- Якщо даних нема в пошуку — пиши «нема даних», не здогадуйся.
- Не давай рекомендацій купувати чи продавати.
- Пиши українською, простими словами, коротко.
- У кінці — рейтинг від найкращої до найгіршої, одним реченням чому.
- Після рейтингу додай блок ```json з масивом об'єктів, по одному на компанію, ключі: company, ticker, price, pe, loss_years, verdict, trouble, source. Значення короткі, verdict одне з: проходить/спостерігати/відмова, trouble: зовні/всередині/змішана. Де нема даних — "нема даних"."""


def parse_companies(prompt: str) -> list[str] | None:
    """Return company list if prompt is a відсів command, else None.

    Empty list means the command was given without companies (show usage).
    """
    match = _TRIGGER_RE.match(prompt or "")
    if not match:
        return None
    rest = prompt[match.end():].strip()
    if not rest:
        return []
    parts = re.split(r"[,\n;]+", rest)
    companies = [p.strip(" .-") for p in parts]
    return [c for c in companies if c]


def build_prompt(companies: list[str], search_blocks: list[str],
                 search_available: bool) -> str:
    today = date.today().isoformat()
    header = (
        f"Сьогодні {today}. Компанії для відсіву ({len(companies)}): "
        + ", ".join(companies)
        + "\n\n"
    )
    if search_available:
        body = "Результати пошуку по кожній компанії:\n\n" + "\n\n".join(search_blocks)
    else:
        body = (
            "УВАГА: вебпошук недоступний (нема ключа Tavily або пошук не дав "
            "результатів). Чесно напиши на початку відповіді, що цифри не "
            "перевірені пошуком, і став «нема даних» там, де не впевнений. "
            "Не вигадуй цін і цифр."
        )
    return header + body + "\n\n" + SCREENING_RULES


def run_gate_check(companies: list[str]) -> dict:
    """Run screening; returns {"answer", "provider", "search_label"}."""
    from core.llm import route_llm
    from core.search import search_web

    truncated = len(companies) > MAX_COMPANIES
    companies = companies[:MAX_COMPANIES]

    t_start = time.perf_counter()

    def _search_one(company: str) -> str | None:
        query = (
            f"{company} stock price 52 week high P/E ratio dividend yield "
            f"net income last 5 years revenue debt"
        )[:200]
        try:
            result = search_web(query, max_results=4)
        except Exception as e:  # search must never break the command
            logger.warning("Gate-check search failed for %s: %s", company, e)
            return None
        return f"### {company}\n{result}" if result else None

    # Parallel searches: 10 companies cost ~1 search of wall time, not 10.
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=min(len(companies), 5)) as pool:
        search_blocks = [b for b in pool.map(_search_one, companies) if b]
    t_search = time.perf_counter()

    search_available = bool(search_blocks)
    prompt = build_prompt(companies, search_blocks, search_available)
    answer, provider = route_llm(
        [
            {"role": "system", "content": "Ти — фінансовий аналітик-відсівник. "
                                          "Тільки факти з джерелами, без вигадок."},
            {"role": "user", "content": prompt},
        ],
        task_type="general",  # existing routing: Kimi chat, OpenRouter backup
    )
    t_llm = time.perf_counter()
    if truncated:
        answer = (f"Узяла перші {MAX_COMPANIES} компаній — більше за раз "
                  f"не перевіряю, щоб не плутати цифри.\n\n" + answer)
    if not search_available:
        answer = ("⚠️ Вебпошук недоступний, тому цифри нижче не перевірені "
                  "джерелами.\n\n" + answer)
    # Shared results tab: append one row per company; report honestly.
    try:
        from core.sheet_results import append_rows, parse_result_rows, strip_json_block
        rows = parse_result_rows(answer)
        answer = strip_json_block(answer)
        ok, msg = append_rows(rows)
        answer += ("\n\n📋 " + msg + "." if ok else
                   "\n\n⚠️ У таблицю результат не записався: " + msg + ".")
    except Exception as e:
        logger.warning("gate-check sheet write failed: %s", e)
        answer += "\n\n⚠️ У таблицю результат не записався (помилка запису)."
    logger.info(
        "gate-check timing: companies=%d search=%.1fs llm=%.1fs sheet=%.1fs "
        "total=%.1fs provider=%s prompt_chars=%d",
        len(companies), t_search - t_start, t_llm - t_search,
        time.perf_counter() - t_llm, time.perf_counter() - t_start,
        provider, len(prompt),
    )
    return {
        "answer": answer,
        "provider": provider,
        "search_label": "🔍 відсів" if search_available else "💭 відсів без пошуку",
    }
