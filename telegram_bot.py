"""Telegram front door for the personal agent.

Prepared 13 Dec 2026 after Meta removed the WhatsApp test number and its
WhatsApp Business account: the webhook stayed configured, but no number
was attached to the app, so messages never reached this server.

This module reuses the exact document pipeline built for WhatsApp
(NVIDIA PDF OCR -> synthesis summary) and the same agent core for text.
It changes nothing about the WhatsApp path; both routers can coexist.

Configuration (Render -> Environment), all read at call time so tests and
redeploys pick up fresh values without code changes:

- TELEGRAM_BOT_TOKEN        token from @BotFather (required)
- TELEGRAM_WEBHOOK_SECRET   any random string; must match the secret_token
                            given to setWebhook (required)
- TELEGRAM_ALLOWED_USER_IDS comma-separated numeric Telegram user ids
                            allowed to use the agent. Until this is set,
                            the bot only replies with the sender's own id
                            so it can be copied into Render -- it does not
                            process messages or documents for anyone.

Setup once the token exists:
    https://api.telegram.org/bot<TOKEN>/setWebhook
        ?url=https://agent-tikq.onrender.com/telegram
        &secret_token=<TELEGRAM_WEBHOOK_SECRET>

Telegram keeps undelivered updates for up to 24 hours and repeats a
webhook delivery that does not get a 2XX answer, so a sleeping free
Render instance delays the first reply instead of losing the message.
Bots can download files of up to 20 MB via getFile.
"""
import hmac
import logging
import os
import threading
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from typing import Iterator, Optional, Set

import httpx
from fastapi import APIRouter, BackgroundTasks, HTTPException, Request, Response

from core.agent import process_user_message
from core.db import save_message
from core.session_continuity import session_turn
from whatsapp import (
    UPLOAD_DIR,
    _chunk,
    _extract_document_text,
    _safe_upload_name,
    _save_history_best_effort,
    _summarize_document_text,
)

logger = logging.getLogger(__name__)
router = APIRouter()

_seen_update_ids: Set[int] = set()


def _bot_token() -> str:
    return os.getenv("TELEGRAM_BOT_TOKEN", "").strip()


def _webhook_secret() -> str:
    return os.getenv("TELEGRAM_WEBHOOK_SECRET", "").strip()


def _allowed_user_ids() -> Set[int]:
    raw = os.getenv("TELEGRAM_ALLOWED_USER_IDS", "")
    ids = set()
    for part in raw.split(","):
        part = part.strip()
        if part.isdigit():
            ids.add(int(part))
    return ids


def _api_url(method: str) -> str:
    return f"https://api.telegram.org/bot{_bot_token()}/{method}"


def send_message(chat_id: int, text: str) -> None:
    """Send a reply, chunked to Telegram's 4096-character limit."""
    for chunk in _chunk(text, size=4096):
        try:
            with httpx.Client(timeout=30) as client:
                from core.answer_format import to_telegram_html
                resp = client.post(
                    _api_url("sendMessage"),
                    json={"chat_id": chat_id,
                          "text": to_telegram_html(chunk),
                          "parse_mode": "HTML"},
                )
                if resp.status_code >= 400:
                    resp = client.post(
                        _api_url("sendMessage"),
                        json={"chat_id": chat_id, "text": chunk},
                    )
            if resp.status_code >= 400:
                logger.error(
                    "Telegram sendMessage failed: %s %s",
                    resp.status_code, resp.text[:300],
                )
        except Exception:
            logger.exception("Telegram sendMessage network error")


# One shared client: a fresh httpx.Client every 4s meant a fresh
# DNS+TLS handshake per typing ping; on 2 Jan 2027 that path hit
# Errno 101 "Network is unreachable" while sendMessage worked, so
# she saw no «working» sign at all. Reuse connections, short
# timeout, and log a failure streak once (not a traceback every 4s).
_chat_action_client = None  # lazy: import must not open sockets


def _get_chat_action_client():
    global _chat_action_client
    if _chat_action_client is None:
        with _chat_action_lock:
            if _chat_action_client is None:
                _chat_action_client = httpx.Client(timeout=5)
    return _chat_action_client
_chat_action_failures = 0
_chat_action_lock = threading.Lock()


def _chat_action_failed(detail: str) -> None:
    global _chat_action_failures
    with _chat_action_lock:
        _chat_action_failures += 1
        n = _chat_action_failures
    if n == 1:
        logger.warning("Telegram sendChatAction FAILED (typing "
                       "indicator invisible): %s", detail)
    elif n % 15 == 0:
        logger.warning("Telegram sendChatAction still failing "
                       "(%d in a row): %s", n, detail)


def send_chat_action(chat_id: int, action: str = "typing") -> None:
    """Show «друкує…» in the chat. Telegram keeps it for ~5 seconds,
    so long work must repeat it (see typing_indicator). Failures are
    logged once per streak, never raised -- the indicator must not
    break the actual reply. The «взяв» status message is the
    reliable visible sign; typing is only a bonus."""
    global _chat_action_failures
    try:
        resp = _get_chat_action_client().post(
            _api_url("sendChatAction"),
            json={"chat_id": chat_id, "action": action},
        )
        if resp.status_code >= 400:
            _chat_action_failed(
                f"HTTP {resp.status_code} {resp.text[:200]}")
            return
        with _chat_action_lock:
            recovered = _chat_action_failures
            _chat_action_failures = 0
        if recovered:
            logger.info("Telegram sendChatAction recovered after "
                        "%d failures", recovered)
    except Exception as e:
        _chat_action_failed(f"{type(e).__name__}: {e}")


TAKEN_STATUS = "⏳ Взяв завдання, працюю…"


@contextmanager
def typing_indicator(chat_id: int, announce: bool = True) -> Iterator[None]:
    """Immediate «взяв» status plus a repeating typing indicator.

    Ruslana could not tell whether the bot was asleep, had taken the
    task, or was working: all three looked identical. Now taking a
    task is visible at once (status message) and work stays visible
    (typing repeated every 4 s, inside Telegram's ~5 s window) until
    the reply is sent. announce=False when a caller already sent the
    status (voice -> text), so she does not get it twice.
    """
    if announce:
        send_message(chat_id, TAKEN_STATUS)
    stop = threading.Event()

    def _repeat() -> None:
        while not stop.is_set():
            send_chat_action(chat_id, "typing")
            stop.wait(4)

    thread = threading.Thread(target=_repeat, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=5)


def download_telegram_file(
    file_id: str,
    filename: Optional[str] = None,
    upload_dir: Path = UPLOAD_DIR,
) -> Path:
    """Download a Telegram document via getFile (bots: up to 20 MB).

    Step 1 resolves the file id to a server-side path; step 2 fetches the
    bytes. Raises on any HTTP failure -- callers turn that into a reply.
    """
    with httpx.Client(timeout=60) as client:
        meta_resp = client.get(_api_url("getFile"), params={"file_id": file_id})
        meta_resp.raise_for_status()
        result = meta_resp.json().get("result") or {}
        file_path = result.get("file_path")
        if not file_path:
            raise RuntimeError("Telegram getFile returned no file_path")

        file_resp = client.get(
            f"https://api.telegram.org/file/bot{_bot_token()}/{file_path}"
        )
        file_resp.raise_for_status()
        content = file_resp.content

    upload_dir.mkdir(parents=True, exist_ok=True)
    dest = upload_dir / _safe_upload_name(filename)
    dest.write_bytes(content)
    return dest


def parse_update(update: dict) -> Optional[dict]:
    """Normalise a Telegram update to the fields the dispatcher needs."""
    msg = update.get("message") or update.get("edited_message")
    if not msg:
        return None
    sender = msg.get("from") or {}
    chat = msg.get("chat") or {}
    document = msg.get("document") or {}
    return {
        "update_id": update.get("update_id"),
        "user_id": sender.get("id"),
        "chat_id": chat.get("id"),
        "text": msg.get("text") or "",
        "caption": msg.get("caption") or "",
        "document": document or None,
        "has_photo": bool(msg.get("photo")),
        "voice": msg.get("voice") or msg.get("audio") or None,
    }


def process_text_and_reply(chat_id: int, user_id: int, text: str,
                           announce: bool = True) -> None:
    session_id = f"tg_{user_id}"
    # «Взяв» BEFORE the queue: inside session_turn a second message
    # was invisible until the first task finished (2 Jan 2027 she
    # could not tell queued from asleep). One task at a time,
    # arrival order, save inside the turn (29 Dec 2026 row overwrite).
    if announce:
        send_message(chat_id, TAKEN_STATUS)
        logger.info("telegram task taken/queued user=%s chars=%d",
                    user_id, len(text or ""))
    with session_turn(session_id), typing_indicator(chat_id, announce=False):
        try:
            save_message(session_id, "user", text)
            result = process_user_message(
                prompt=text,
                session_id=session_id,
                use_search=True,
                provider_override="Auto (Default)",
            )
            answer = result.get("answer", "Sorry, I couldn't process that.")
            save_message(session_id, "assistant", answer)
            send_message(chat_id, answer)
        except Exception:
            logger.exception("Telegram text processing FAILED user=%s "
                             "chat=%s chars=%d (something went wrong; "
                             "user sent the generic failure reply)",
                             user_id, chat_id, len(text or ""))
            send_message(chat_id, "Щось пішло не так. Спробуй, будь ласка, ще раз.")


def process_document_and_reply(
    chat_id: int,
    user_id: int,
    file_id: str,
    filename: Optional[str] = None,
    caption: str = "",
    mime_type: str = "",
) -> None:
    """Same PDF flow as WhatsApp: download -> OCR -> summary/answer."""
    session_id = f"tg_{user_id}"
    display_name = PurePosixPath(filename or "document.pdf").name
    is_pdf = mime_type == "application/pdf" or display_name.lower().endswith(".pdf")
    if not is_pdf:
        send_message(
            chat_id,
            "Поки що я вмію читати тільки PDF-документи. "
            f"Файл «{display_name}» прочитати не зможу — надішли, будь ласка, PDF.",
        )
        return

    send_message(chat_id, TAKEN_STATUS)
    with session_turn(session_id), typing_indicator(chat_id, announce=False):
        _process_pdf_and_reply(chat_id, session_id, file_id,
                               display_name, caption)


def _process_pdf_and_reply(chat_id, session_id, file_id, display_name,
                           caption) -> None:
    try:
        filepath = download_telegram_file(file_id, filename=display_name)
    except Exception:
        logger.exception("Telegram document download failed for %s", user_id)
        send_message(
            chat_id,
            "Не вдалося завантажити документ із Telegram. "
            "Якщо файл більший за 20 МБ, бот його не отримає. "
            "Спробуй, будь ласка, надіслати його ще раз.",
        )
        return

    try:
        ocr = _extract_document_text(filepath)
    except Exception as e:
        logger.exception("Document OCR raised for %s: %s", filepath, e)
        ocr = {"status": "failed", "error": str(e)}

    if ocr.get("status") != "success" or not (ocr.get("text") or "").strip():
        send_message(
            chat_id,
            f"Отримала документ «{display_name}», але не змогла прочитати його текст. "
            "Можливо, файл пошкоджений або це скан поганої якості.",
        )
        return

    try:
        answer = _summarize_document_text(ocr["text"], caption, display_name)
    except Exception:
        logger.exception("Document summarisation failed for %s", filepath)
        send_message(
            chat_id,
            f"Прочитала документ «{display_name}», але не змогла зробити виклад — "
            "модель зараз недоступна. Спробуй трохи пізніше.",
        )
        return

    _save_history_best_effort(
        session_id, "user", caption.strip() or f"[Telegram document: {display_name}]"
    )
    _save_history_best_effort(session_id, "assistant", answer)
    send_message(chat_id, answer)


def transcribe_voice(file_id: str) -> str:
    """Download a Telegram voice message and transcribe via OpenRouter Whisper."""
    import base64
    from core.config import OPENROUTER_API_KEY
    path = download_telegram_file(file_id, "voice.ogg")
    audio_b64 = base64.b64encode(path.read_bytes()).decode()
    with httpx.Client(timeout=60) as client:
        resp = client.post(
            "https://openrouter.ai/api/v1/audio/transcriptions",
            headers={"Authorization": f"Bearer {OPENROUTER_API_KEY}"},
            json={"model": "openai/whisper-large-v3-turbo",
                  "input_audio": {"data": audio_b64, "format": "ogg"},
                  "language": "uk"},
        )
        resp.raise_for_status()
        return (resp.json().get("text") or "").strip()


def process_voice_and_reply(chat_id: int, user_id: int, file_id: str) -> None:
    with typing_indicator(chat_id):
        try:
            text = transcribe_voice(file_id)
        except Exception:
            logger.exception("Voice transcription failed for %s", user_id)
            send_message(chat_id, "Не вдалося розпізнати голосове. Спробуй ще раз або напиши текстом.")
            return
        if not text:
            send_message(chat_id, "Голосове порожнє, нічого не розчув.")
            return
        send_message(chat_id, f"🎙 Почув: «{text}»")
        # announce=True: the inner call may queue behind another
        # task, and queued must stay visible.
        process_text_and_reply(chat_id, user_id, text, announce=True)


COMMANDS = {
    "/prices": "Перевір ціни, хто нижче межі купівлі?",
    "/journal": "журнал поправок",
    "/improve": None,  # handled in code, NVIDIA only on this press
    "/help": None,
}
HELP_TEXT = ("Що я вмію:\n"
             "• Говори або пиши своїми словами — я розумію.\n"
             "• /prices — хто впав нижче межі купівлі\n"
             "• відсів: Назва (ТІКЕР) — первинний аналіз, результат у вкладку\n"
             "• поправка: <правило> — записати правило\n"
             "• /journal — журнал поправок\n"
             "• /improve — що можна вдосконалити (перевірка тільки "
             "на натискання)\n"
             "• Надішли PDF файлом — прочитаю і підсумую")


def process_improve_and_reply(chat_id: int, user_id: int = None) -> None:
    """«/improve» — improvement review only when Ruslana presses it.
    No daily schedule; NVIDIA is called only here."""
    send_message(chat_id, TAKEN_STATUS)
    with session_turn(f"tg_{user_id or chat_id}"), typing_indicator(chat_id, announce=False):
        try:
            from core.background import run_background
            result = run_background(trigger="improve")
            text = result.get("text") or "Перевірку відкладено."
        except Exception:
            logger.exception("/improve failed")
            text = ("Перевірка не вдалася, нічого не змінилося. "
                    "Спробуй /improve ще раз пізніше.")
        send_message(chat_id, text)


def queue_update(background_tasks: BackgroundTasks, update: dict) -> None:
    parsed = parse_update(update)
    if not parsed or parsed["chat_id"] is None or parsed["user_id"] is None:
        return
    chat_id, user_id = parsed["chat_id"], parsed["user_id"]

    allowed = _allowed_user_ids()
    if user_id not in allowed:
        # Setup helper and access control in one: an unknown sender learns
        # only their own id; nothing is processed for them.
        background_tasks.add_task(
            send_message,
            chat_id,
            "Цей бот приватний. Твій Telegram ID: "
            f"{user_id}. Додай його в Render у TELEGRAM_ALLOWED_USER_IDS, "
            "і я почну відповідати.",
        )
        return

    if parsed["document"]:
        doc = parsed["document"]
        background_tasks.add_task(
            process_document_and_reply,
            chat_id,
            user_id,
            doc.get("file_id", ""),
            doc.get("file_name"),
            parsed["caption"],
            doc.get("mime_type", ""),
        )
    elif parsed["text"].strip().split()[0].lower().split("@")[0] in COMMANDS if parsed["text"].strip() else False:
        cmd = parsed["text"].strip().split()[0].lower().split("@")[0]
        if cmd == "/improve":
            background_tasks.add_task(process_improve_and_reply, chat_id, user_id)
        elif cmd == "/help":
            background_tasks.add_task(send_message, chat_id, HELP_TEXT)
        else:
            background_tasks.add_task(
                process_text_and_reply, chat_id, user_id, COMMANDS[cmd])
    elif parsed.get("voice"):
        background_tasks.add_task(
            process_voice_and_reply, chat_id, user_id,
            parsed["voice"].get("file_id", ""),
        )
    elif parsed["text"].strip():
        background_tasks.add_task(
            process_text_and_reply, chat_id, user_id, parsed["text"]
        )
    elif parsed["has_photo"]:
        background_tasks.add_task(
            send_message,
            chat_id,
            "Фото я поки що читати не вмію — ця функція ще не підключена. "
            "Можу прочитати PDF-документ, якщо надішлеш його файлом.",
        )
    else:
        background_tasks.add_task(
            send_message,
            chat_id,
            "Напиши текстом, надішли голосове або PDF-документ файлом.",
        )


@router.post("/telegram")
async def receive_update(request: Request, background_tasks: BackgroundTasks):
    if not _bot_token() or not _webhook_secret():
        logger.warning("Telegram credentials missing. Rejecting webhook.")
        raise HTTPException(status_code=503, detail="Telegram integration not configured.")

    secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if not hmac.compare_digest(secret, _webhook_secret()):
        logger.warning("Telegram webhook secret mismatch.")
        raise HTTPException(status_code=403)

    update = await request.json()
    update_id = update.get("update_id")
    if update_id is not None:
        if update_id in _seen_update_ids:
            return Response(status_code=200)
        _seen_update_ids.add(update_id)
        if len(_seen_update_ids) > 1000:
            _seen_update_ids.clear()
            _seen_update_ids.add(update_id)
        # The in-memory set dies on sleep; a Telegram redelivery after
        # wake would run the task twice. Claim it in Postgres too.
        try:
            from core.db import claim_telegram_update
            if not claim_telegram_update(update_id):
                return Response(status_code=200)
        except Exception:
            logger.warning("persistent telegram dedupe unavailable",
                           exc_info=True)

    # Answer Telegram immediately; the work runs after the 200.
    queue_update(background_tasks, update)
    return Response(status_code=200)
