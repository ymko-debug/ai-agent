"""Plain-Ukrainian glossary for abbreviations in financial output.

Ruslana's rule (21 Dec 2026): every abbreviation gets its expansion
plus a short explanation or formula in the notes. One glossary here so
company_financials, europe_financials, the US screener and the company
case block all explain the same way. Only abbreviations actually
present in the text are noted, so output stays short.
"""
from __future__ import annotations
import re

# abbreviation -> (expansion, short plain explanation / formula)
GLOSSARY = {
    "FCF": ("Free Cash Flow, вільний грошовий потік",
            "готівка, що лишається власникам після витрат на бізнес; "
            "FCF = OCF − capex"),
    "SBC": ("Share-Based Compensation, оплата акціями",
            "працівникам платять акціями замість грошей: готівка не "
            "йде, але частка власника розмивається; чесний потік — "
            "FCF мінус SBC"),
    "OCF": ("Operating Cash Flow, операційний грошовий потік",
            "готівка від основної діяльності за період, до капітальних "
            "витрат"),
    "capex": ("Capital Expenditures, капітальні витрати",
              "гроші на обладнання, будівлі й інші довгі активи"),
    "NCAV": ("Net Current Asset Value, чисті оборотні активи",
             "NCAV на акцію = (оборотні активи − усі зобов'язання) / "
             "акції в обігу; ціна нижче NCAV — запас міцності"),
    "DCF": ("Discounted Cash Flow, дисконтований грошовий потік",
            "оцінка компанії за майбутніми потоками, приведеними до "
            "сьогоднішньої вартості ставкою дисконту"),
    "P/E": ("Price/Earnings, ціна до прибутку",
            "P/E = ціна акції / прибуток на акцію; скільки років "
            "прибутку закладено в ціну"),
    "P/B": ("Price/Book, ціна до балансової вартості",
            "P/B = ціна акції / власний капітал на акцію"),
    "EPS": ("Earnings Per Share, прибуток на акцію",
            "EPS = чистий прибуток / кількість акцій"),
    "ROE": ("Return on Equity, рентабельність власного капіталу",
            "ROE = чистий прибуток / власний капітал"),
    "ROIC": ("Return on Invested Capital, віддача на вкладений капітал",
             "скільки прибутку дає кожна одиниця вкладеного в бізнес "
             "капіталу"),
    "EBITDA": ("Earnings Before Interest, Taxes, Depreciation and "
               "Amortisation",
               "прибуток до відсотків, податків і амортизації; не "
               "готівка, обережно з ним"),
    "ADS": ("American Depositary Share, американська депозитарна акція",
            "папір у США, що відповідає певній кількості звичайних "
            "акцій іноземної компанії; без коефіцієнта ціну з "
            "балансом не ділять"),
    "IFRS": ("International Financial Reporting Standards, міжнародні "
             "стандарти фінансової звітності",
             "правила звітності поза США; іноземні емітенти в США "
             "звітують за ними у формі 20-F"),
    "ESEF": ("European Single Electronic Format, єдиний європейський "
             "електронний формат",
             "машинно-читні річні звіти європейських компаній"),
    "LEI": ("Legal Entity Identifier, ідентифікатор юридичної особи",
            "унікальний код компанії у світових реєстрах"),
    "XBRL": ("eXtensible Business Reporting Language",
             "машинні мітки на цифрах у звіті, за якими інструмент "
             "читає дані сам, без ручного переписування"),
    "SEC": ("Securities and Exchange Commission, Комісія з цінних "
            "паперів США",
            "регулятор, у якого компанії подають звіти"),
    "EDGAR": ("Electronic Data Gathering and Retrieval",
              "безкоштовна база звітів компаній при SEC"),
    "20-F": ("річний звіт іноземної компанії в SEC",
             "аналог 10-K для іноземних емітентів; квартали вони "
             "дають формою 6-K, зазвичай без машинних міток"),
    "6-K": ("поточний звіт іноземної компанії в SEC",
            "квартальні результати й новини; цифри зазвичай у тексті, "
            "без машинних міток"),
    "10-K": ("річний звіт американської компанії в SEC",
             "аудований, з машинними мітками"),
    "10-Q": ("квартальний звіт американської компанії в SEC",
             "з машинними мітками, баланс не старший за квартал"),
    "net-net": ("компанія дешевша за свої чисті оборотні активи",
                "ціна нижче NCAV; межа Грема — ціна до 2/3 NCAV"),
}

_ORDER = list(GLOSSARY)


def found_in(text: str) -> list[str]:
    """Abbreviations from the glossary present in text, glossary order."""
    found = []
    for abbr in _ORDER:
        if re.search(r"(?<![A-Za-z0-9])" + re.escape(abbr) +
                     r"(?![A-Za-z0-9])", text, re.IGNORECASE):
            found.append(abbr)
    return found


def note_line(abbr: str) -> str:
    expansion, explanation = GLOSSARY[abbr]
    return f"{abbr} ({expansion}) — {explanation}."


def notes_for(text: str) -> str:
    """Notes block for abbreviations in text, '' when none."""
    found = found_in(text)
    if not found:
        return ""
    return ("Нотатки (скорочення простими словами):\n"
            + "\n".join("- " + note_line(a) for a in found))


def append_notes(text: str) -> str:
    notes = notes_for(text)
    return text + ("\n" + notes if notes else "")
