import asyncio, hashlib, hmac, logging, os, re, json, threading, sys, traceback, uuid
from pathlib import Path, PurePosixPath

from typing import Optional, Set
import httpx
from fastapi import APIRouter, BackgroundTasks, HTTPException, Query, Request, Response
from core.agent import process_user_message
from core.db import save_message
from core.llm import route_llm
from core.config import WA_TOKEN, WA_PHONE_ID, WA_APP_SECRET, WA_VERIFY_TOKEN

logger = logging.getLogger(__name__)
router = APIRouter()

UPLOAD_DIR = Path("uploads")
GRAPH_API_VERSION = "v21.0"
# Cap OCR text sent to the summariser so a huge document cannot blow up the
# request; the reply prompt notes when truncation happened.
MAX_DOCUMENT_CHARS = 50_000

_seen_ids: Set[str] = set()


def _verify_signature(body: bytes, sig_header: str) -> bool:
    if not sig_header or not sig_header.startswith("sha256="):
        return False
    expected = hmac.new(
        WA_APP_SECRET.encode(), body, hashlib.sha256
    ).hexdigest()
    # Fixed slicing lint by explicit str type hint
    return hmac.compare_digest(expected, sig_header[7:])


def _strip_markdown(text: str) -> str:
    text = re.sub(r"^#{1,6}\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"\*\*(.*?)\*\*", r"*\1*", text)
    text = re.sub(r"`{3}.*?\n(.*?)`{3}", r"\1", text, flags=re.DOTALL)
    text = re.sub(r"`(.*?)`", r"\1", text)
    text = re.sub(r"\[(.*?)\]\(.*?\)", r"\1", text)
    return text.strip()


def _chunk(text: str, size: int = 4096) -> list[str]:
    if len(text) <= size:
        return [text]
    chunks, current = [], []
    for para in text.split("\n\n"):
        if sum(len(p) for p in current) + len(para) + 2 > size:
            chunks.append("\n\n".join(current))
            current = [para]
        else:
            current.append(para)
    if current:
        chunks.append("\n\n".join(current))
    return chunks or [text[:size]]


def _send_message_sync(to: str, text: str) -> None:
    # Using v18.0 as per user's proven suggestion
    url = f"https://graph.facebook.com/v18.0/{WA_PHONE_ID}/messages"
    headers = {
        "Authorization": f"Bearer {WA_TOKEN}",
        "Content-Type": "application/json",
    }
    with httpx.Client(timeout=30) as client:
        # Simplified payload as per user's suggestion
        payload = {
            "messaging_product": "whatsapp",
            "to": to,
            "type": "text",
            "text": {"body": text}
        }
        print(f">>> Sending WhatsApp reply to {to}: {text[:50]}...", flush=True)
        try:
            resp = client.post(url, headers=headers, json=payload)
            print(f">>> WhatsApp API Status: {resp.status_code}", flush=True)
            if resp.status_code >= 400:
                print(f">>> WhatsApp API Error: {resp.text}", flush=True)
        except Exception as e:
            print(f">>> WhatsApp API Network Error: {e}", flush=True)


async def _send_message(to: str, text: str) -> None:
    # Just a wrapper for the sync version to keep compatibility if needed elsewhere
    _send_message_sync(to, text)


def _send_reply(sender: str, text: str) -> None:
    """Send a reply, chunked to WhatsApp's per-message size limit."""
    for chunk in _chunk(_strip_markdown(text)):
        _send_message_sync(sender, chunk)


def _safe_upload_name(filename: Optional[str], fallback_ext: str = ".pdf") -> str:
    """Path-traversal-safe upload filename (same pattern as main.py /upload).

    A unique prefix prevents one document overwriting another with the
    same name.
    """
    safe_name = PurePosixPath(filename or "").name.strip()
    if not safe_name:
        safe_name = f"document{fallback_ext}"
    return f"{uuid.uuid4().hex[:8]}_{safe_name}"


def download_whatsapp_media(
    media_id: str,
    filename: Optional[str] = None,
    upload_dir: Path = UPLOAD_DIR,
) -> Path:
    """Download a WhatsApp media object via the Meta Graph API.

    Step 1 resolves the media id to a short-lived download URL;
    step 2 fetches the bytes. Both calls carry the bearer token.
    Raises on any HTTP failure — callers turn that into a user reply.
    """
    headers = {"Authorization": f"Bearer {WA_TOKEN}"}
    with httpx.Client(timeout=60) as client:
        meta_resp = client.get(
            f"https://graph.facebook.com/{GRAPH_API_VERSION}/{media_id}",
            headers=headers,
        )
        meta_resp.raise_for_status()
        download_url = meta_resp.json().get("url")
        if not download_url:
            raise RuntimeError("Graph API returned no download URL for media")

        file_resp = client.get(download_url, headers=headers)
        file_resp.raise_for_status()
        content = file_resp.content

    upload_dir.mkdir(parents=True, exist_ok=True)
    dest = upload_dir / _safe_upload_name(filename)
    dest.write_bytes(content)
    return dest


def _extract_document_text(filepath: Path) -> dict:
    """Run the existing NVIDIA PDF OCR skill on a downloaded document."""
    from skills.pdfocrnvidia import run as pdf_ocr_run

    return pdf_ocr_run({"filepath": str(filepath)})


def _summarize_document_text(text: str, caption: str, filename: str) -> str:
    """Summarise extracted document text through the existing LLM routing."""
    instruction = caption.strip() or (
        "Give a short summary of this document, then list the key facts, "
        "dates and amounts it contains."
    )
    truncated = len(text) > MAX_DOCUMENT_CHARS
    body = text[:MAX_DOCUMENT_CHARS]
    prompt = (
        f"The user sent a document ({filename}) via WhatsApp.\n"
        f"User instruction: {instruction}\n\n"
        "Answer using ONLY the document text below. If the document does "
        "not contain the answer, say so plainly — never invent contents. "
        "Reply in the same language as the user instruction; if there is "
        "no instruction, reply in Ukrainian."
        + ("\nNote: the document text was truncated for length." if truncated else "")
        + f"\n\n--- DOCUMENT TEXT ---\n{body}"
    )
    answer, provider = route_llm(
        [{"role": "user", "content": prompt}],
        task_type="synthesis",
    )
    if provider == "Error" or not (answer or "").strip():
        raise RuntimeError(f"LLM summarisation failed ({provider})")
    return answer.strip()


def _save_history_best_effort(session_id: str, role: str, text: str) -> None:
    """History saving must never block the document task itself."""
    try:
        save_message(session_id, role, text)
    except Exception as e:
        logger.warning("Could not save WhatsApp history (%s): %s", role, e)


def process_document_and_reply(
    sender: str,
    media_id: str,
    filename: Optional[str] = None,
    caption: str = "",
    mime_type: str = "",
) -> None:
    """Download a WhatsApp document, OCR it, summarise, reply.

    Only PDF is wired up (via skills/pdfocrnvidia.py). Anything else gets
    an honest 'not yet' reply instead of being silently dropped.
    """
    session_id = f"wa_{sender}"
    display_name = PurePosixPath(filename or "document.pdf").name
    is_pdf = mime_type == "application/pdf" or display_name.lower().endswith(".pdf")
    if not is_pdf:
        _send_reply(
            sender,
            "Поки що я вмію читати тільки PDF-документи. "
            f"Файл «{display_name}» прочитати не зможу — надішли, будь ласка, PDF.",
        )
        return

    try:
        filepath = download_whatsapp_media(media_id, filename=display_name)
    except Exception as e:
        logger.exception("WhatsApp media download failed for %s: %s", sender, e)
        _send_reply(
            sender,
            "Не вдалося завантажити документ із WhatsApp. "
            "Спробуй, будь ласка, надіслати його ще раз.",
        )
        return

    try:
        ocr = _extract_document_text(filepath)
    except Exception as e:
        logger.exception("Document OCR raised for %s: %s", filepath, e)
        ocr = {"status": "failed", "error": str(e)}

    if ocr.get("status") != "success" or not (ocr.get("text") or "").strip():
        logger.error(
            "Document OCR failed for %s: %s", filepath, ocr.get("error", "no text extracted")
        )
        _send_reply(
            sender,
            f"Отримала документ «{display_name}», але не змогла прочитати його текст. "
            "Можливо, файл пошкоджений або це скан поганої якості.",
        )
        return

    try:
        answer = _summarize_document_text(ocr["text"], caption, display_name)
    except Exception as e:
        logger.exception("Document summarisation failed for %s: %s", filepath, e)
        _send_reply(
            sender,
            f"Прочитала документ «{display_name}», але не змогла зробити виклад — "
            "модель зараз недоступна. Спробуй трохи пізніше.",
        )
        return

    _save_history_best_effort(
        session_id, "user", caption.strip() or f"[WhatsApp document: {display_name}]"
    )
    _save_history_best_effort(session_id, "assistant", answer)
    _send_reply(sender, answer)


def process_image_and_reply(sender: str, caption: str = "") -> None:
    """Images: no general vision path exists yet — say so honestly.

    The image is deliberately not downloaded: there is no reader for it,
    so keeping a private copy would serve no purpose.
    """
    _send_reply(
        sender,
        "Фото я поки що читати не вмію — ця функція ще не підключена. "
        "Можу прочитати PDF-документ, якщо надішлеш його файлом.",
    )


def process_unsupported_and_reply(sender: str, msg_type: str) -> None:
    _send_reply(
        sender,
        "Такий тип повідомлення я поки що не обробляю. "
        "Напиши текстом або надішли PDF-документ файлом.",
    )


def parse_incoming_message(msg: dict) -> dict:
    """Normalise a WhatsApp webhook message into a dispatchable dict."""
    msg_type = msg.get("type", "")
    parsed = {"type": msg_type, "sender": msg.get("from", ""), "text": "",
              "media_id": "", "filename": None, "caption": "", "mime_type": ""}
    if msg_type == "text":
        parsed["text"] = (msg.get("text") or {}).get("body", "") or ""
    elif msg_type == "document":
        doc = msg.get("document") or {}
        parsed.update(
            media_id=doc.get("id", ""),
            filename=doc.get("filename"),
            caption=doc.get("caption", "") or "",
            mime_type=doc.get("mime_type", "") or "",
        )
    elif msg_type == "image":
        img = msg.get("image") or {}
        parsed.update(
            media_id=img.get("id", ""),
            caption=img.get("caption", "") or "",
            mime_type=img.get("mime_type", "") or "",
        )
    return parsed


def queue_incoming_message(background_tasks: BackgroundTasks, msg: dict) -> None:
    """Dispatch by message type. Non-text never reaches the agent as
    empty text (the old behaviour silently dropped attachments)."""
    parsed = parse_incoming_message(msg)
    sender = parsed["sender"]
    msg_type = parsed["type"]

    if msg_type == "text":
        if parsed["text"].strip():
            background_tasks.add_task(process_and_reply, sender, parsed["text"])
        else:
            background_tasks.add_task(
                _send_reply, sender,
                "Порожнє повідомлення. Напиши текстом або надішли PDF-документ.",
            )
    elif msg_type == "document":
        background_tasks.add_task(
            process_document_and_reply,
            sender,
            parsed["media_id"],
            parsed["filename"],
            parsed["caption"],
            parsed["mime_type"],
        )
    elif msg_type == "image":
        background_tasks.add_task(process_image_and_reply, sender, parsed["caption"])
    else:
        logger.info("Unsupported WhatsApp message type %r from %s", msg_type, sender)
        background_tasks.add_task(process_unsupported_and_reply, sender, msg_type)


def process_and_reply(sender: str, text: str) -> None:
    """Official background task pattern: runs AFTER 200 OK is sent to Meta."""
    session_id = f"wa_{sender}"
    try:
        print(f">>> Background task started for {sender}", flush=True)
        # 1. Save user message first
        save_message(session_id, "user", text)
        
        # 2. Call agent
        result = process_user_message(
            prompt=text,
            session_id=session_id,
            use_search=True,
            provider_override="Auto (Default)",
        )
        answer = result.get("answer", "Sorry, I couldn't process that.")
        print(f">>> Agent result ready for {sender}", flush=True)
        
        # 3. Save assistant reply
        save_message(session_id, "assistant", answer)
        
        # 4. Send reply back
        _send_message_sync(sender, answer)
        print(f">>> Background task SUCCESS for {sender}", flush=True)
        
    except Exception as e:
        print(f">>> Background task FAILED for {sender}: {e}", flush=True)
        import traceback
        print(traceback.format_exc(), flush=True)
        try:
            _send_message_sync(sender, "❌ Sorry, I encountered an error processing your message.")
        except:
            pass


@router.get("/whatsapp")
def verify_webhook(
    hub_mode: str = Query(None, alias="hub.mode"),
    hub_challenge: str = Query(None, alias="hub.challenge"),
    hub_verify_token: str = Query(None, alias="hub.verify_token"),
):
    if not all([WA_TOKEN, WA_PHONE_ID, WA_APP_SECRET, WA_VERIFY_TOKEN]):
        logger.warning("WhatsApp credentials missing. Rejecting webhook.")
        raise HTTPException(status_code=503, detail="WhatsApp integration not configured.")

    if hub_mode == "subscribe" and hub_verify_token == WA_VERIFY_TOKEN:
        return Response(content=hub_challenge, media_type="text/plain")
    raise HTTPException(status_code=403)


@router.post("/whatsapp")
async def receive_message(request: Request, background_tasks: BackgroundTasks):
    print(">>> WhatsApp webhook POST received", flush=True)
    if not all([WA_TOKEN, WA_PHONE_ID, WA_APP_SECRET, WA_VERIFY_TOKEN]):
        print(">>> ERROR: Missing WhatsApp credentials", flush=True)
        raise HTTPException(status_code=503, detail="WhatsApp integration not configured.")

    body = await request.body()
    sig = request.headers.get("X-Hub-Signature-256", "")
    if not _verify_signature(body, sig):
        print(">>> ERROR: Signature verification failed", flush=True)
        raise HTTPException(status_code=403)

    payload = await request.json()
    print(f">>> Payload keys: {list(payload.keys())}", flush=True)
    try:
        changes = payload["entry"][0]["changes"][0]["value"]
        if "messages" not in changes:
            print(">>> No messages in payload", flush=True)
            return Response(status_code=200)
        
        msg = changes["messages"][0]
        msg_id = msg.get("id", "")
        if msg_id in _seen_ids:
            print(f">>> Duplicate message {msg_id} skipped", flush=True)
            return Response(status_code=200)
        
        _seen_ids.add(msg_id)
        sender = msg["from"]
        print(f">>> WA incoming from {sender}: type={msg.get('type', '?')}", flush=True)

        # FastAPI BackgroundTask: returns 200 immediately, runs function after.
        # Dispatch by type: text → agent, document → download/OCR/summary,
        # image/other → honest reply. Attachments are no longer dropped.
        queue_incoming_message(background_tasks, msg)
        print(">>> Task queued. Returning 200 to Meta.", flush=True)
        
    except Exception as e:
        print(f">>> Webhook error: {e}", flush=True)

    return Response(status_code=200)

