"""Answer format Ruslana asked for (20 Dec 2026), enforced in code.

Main points bold, little text, no water, no repeats, no visible
asterisks or dashed separator lines. Telegram was sent plain text,
so **bold** showed literally as stars. Now **bold** becomes real
Telegram HTML bold, headings and --- lines are stripped, and a
too-long answer is logged so the length rule is visible, not silent.
"""
import html
import logging
import re

logger = logging.getLogger("answer_format")

MAX_ANSWER_CHARS = 2500


def clean_answer(text: str) -> str:
    lines = []
    for line in (text or "").splitlines():
        stripped = line.strip()
        if re.fullmatch(r"-{3,}|\*{3,}|_{3,}", stripped):
            continue  # separator dashes she asked to remove
        line = re.sub(r"^\s*#{1,6}\s+", "", line)  # markdown headings
        lines.append(line.rstrip())
    out = "\n".join(lines)
    out = re.sub(r"\n{3,}", "\n\n", out).strip()
    if len(out) > MAX_ANSWER_CHARS:
        logger.warning("Answer too long (%d chars, limit %d)",
                       len(out), MAX_ANSWER_CHARS)
    return out


def to_telegram_html(text: str) -> str:
    """**bold** -> <b>bold</b>, everything else escaped. No stars left."""
    cleaned = clean_answer(text)
    parts = re.split(r"\*\*(.+?)\*\*", cleaned, flags=re.S)
    out = []
    for i, part in enumerate(parts):
        esc = html.escape(part)
        out.append(f"<b>{esc}</b>" if i % 2 else esc)
    return "".join(out).replace("*", "")
