"""Telegram front-door tests. Everything external is mocked:
Telegram Bot API, NVIDIA OCR, LLM summarisation, DB history, agent core.
No live keys, no database, no network.
"""
import asyncio
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import telegram_bot


def _update(**message):
    base = {"from": {"id": 111}, "chat": {"id": 222}}
    base.update(message)
    return {"update_id": 1, "message": base}


def test_parse_document_update():
    parsed = telegram_bot.parse_update(_update(
        caption="Який тут дедлайн?",
        document={"file_id": "f-1", "file_name": "contract.pdf",
                  "mime_type": "application/pdf"},
    ))
    assert parsed["user_id"] == 111 and parsed["chat_id"] == 222
    assert parsed["caption"] == "Який тут дедлайн?"
    assert parsed["document"]["file_id"] == "f-1"


def test_unknown_sender_gets_only_their_id(monkeypatch):
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_IDS", "999")
    tasks = MagicMock()
    telegram_bot.queue_update(tasks, _update(text="привіт"))
    fn, chat_id, text = tasks.add_task.call_args[0]
    assert fn is telegram_bot.send_message
    assert chat_id == 222 and "111" in text


def test_allowed_sender_text_reaches_agent(monkeypatch):
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_IDS", "111")
    tasks = MagicMock()
    telegram_bot.queue_update(tasks, _update(text="привіт"))
    fn, chat_id, user_id, text = tasks.add_task.call_args[0]
    assert fn is telegram_bot.process_text_and_reply
    assert (chat_id, user_id, text) == (222, 111, "привіт")


def test_download_file_two_step_and_safe_name(tmp_path, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")
    meta_resp = MagicMock()
    meta_resp.json.return_value = {"result": {"file_path": "documents/file_1.pdf"}}
    meta_resp.raise_for_status.return_value = None
    file_resp = MagicMock()
    file_resp.content = b"%PDF-fake-bytes"
    file_resp.raise_for_status.return_value = None

    client = MagicMock()
    client.get.side_effect = [meta_resp, file_resp]
    client.__enter__.return_value = client
    client.__exit__.return_value = False

    with patch.object(telegram_bot.httpx, "Client", return_value=client):
        dest = telegram_bot.download_telegram_file(
            "f-1", filename="../../evil.pdf", upload_dir=tmp_path
        )
    assert dest.parent == tmp_path
    assert dest.name.endswith("_evil.pdf")
    assert dest.read_bytes() == b"%PDF-fake-bytes"


def test_document_flow_answers_caption_question(tmp_path):
    fake_pdf = tmp_path / "contract.pdf"
    fake_pdf.write_bytes(b"%PDF-fake")
    sent = []
    with patch.object(telegram_bot, "download_telegram_file", return_value=fake_pdf), \
         patch.object(telegram_bot, "_extract_document_text",
                      return_value={"status": "success", "text": "Дедлайн 20 грудня."}), \
         patch.object(telegram_bot, "_summarize_document_text",
                      return_value="Дедлайн — 20 грудня 2026.") as summarise, \
         patch.object(telegram_bot, "_save_history_best_effort"), \
         patch.object(telegram_bot, "send_chat_action"), \
         patch.object(telegram_bot, "send_message",
                      side_effect=lambda chat_id, text: sent.append(text)):
        telegram_bot.process_document_and_reply(
            222, 111, "f-1", "contract.pdf", "Який тут дедлайн?", "application/pdf"
        )
    assert sent == [telegram_bot.TAKEN_STATUS, "Дедлайн — 20 грудня 2026."]
    assert summarise.call_args[0][1] == "Який тут дедлайн?"


def test_non_pdf_declined_honestly():
    sent = []
    with patch.object(telegram_bot, "send_message",
                      side_effect=lambda chat_id, text: sent.append(text)):
        telegram_bot.process_document_and_reply(
            222, 111, "f-2", "notes.docx", "", "application/msword"
        )
    assert len(sent) == 1 and "тільки PDF" in sent[0]


def test_webhook_rejects_wrong_secret(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "right-secret")
    request = MagicMock()
    request.headers = {"X-Telegram-Bot-Api-Secret-Token": "wrong"}
    try:
        asyncio.run(telegram_bot.receive_update(request, MagicMock()))
        raise AssertionError("expected HTTPException")
    except telegram_bot.HTTPException as e:
        assert e.status_code == 403


def test_webhook_unconfigured_is_503(monkeypatch):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_WEBHOOK_SECRET", raising=False)
    request = MagicMock()
    request.headers = {}
    try:
        asyncio.run(telegram_bot.receive_update(request, MagicMock()))
        raise AssertionError("expected HTTPException")
    except telegram_bot.HTTPException as e:
        assert e.status_code == 503

def test_parse_voice_update():
    from telegram_bot import parse_update
    u = {"message": {"from": {"id": 1}, "chat": {"id": 2},
                     "voice": {"file_id": "abc", "duration": 5}}}
    p = parse_update(u)
    assert p["voice"]["file_id"] == "abc"


def test_text_flow_announces_taken_then_answers():
    sent, actions = [], []
    with patch.object(telegram_bot, "save_message"), \
         patch.object(telegram_bot, "process_user_message",
                      return_value={"answer": "Готово."}), \
         patch.object(telegram_bot, "send_chat_action",
                      side_effect=lambda cid, a="typing": actions.append(a)), \
         patch.object(telegram_bot, "send_message",
                      side_effect=lambda cid, text: sent.append(text)):
        telegram_bot.process_text_and_reply(222, 111, "привіт")
    assert sent == [telegram_bot.TAKEN_STATUS, "Готово."]
    assert actions and all(a == "typing" for a in actions)


def test_typing_repeats_every_4s_and_stops():
    import time
    calls = []
    with patch.object(telegram_bot, "send_message"), \
         patch.object(telegram_bot, "send_chat_action",
                      side_effect=lambda cid, a="typing": calls.append(time.monotonic())):
        with telegram_bot.typing_indicator(222):
            time.sleep(0.05)
    assert len(calls) == 1  # immediate, then every 4 s
    # announce=False sends no status (voice -> text path)
    sent = []
    with patch.object(telegram_bot, "send_chat_action"), \
         patch.object(telegram_bot, "send_message",
                      side_effect=lambda cid, text: sent.append(text)):
        with telegram_bot.typing_indicator(222, announce=False):
            pass
    assert sent == []


def test_send_chat_action_posts_typing(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")
    resp = MagicMock(status_code=200)
    client = MagicMock()
    client.post.return_value = resp
    with patch.object(telegram_bot, "_get_chat_action_client",
                      return_value=client):
        telegram_bot.send_chat_action(222)
    url, kwargs = client.post.call_args[0][0], client.post.call_args[1]
    assert url.endswith("/sendChatAction")
    assert kwargs["json"] == {"chat_id": 222, "action": "typing"}


def test_send_chat_action_failure_never_raises(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")
    client = MagicMock()
    client.post.side_effect = RuntimeError("down")
    with patch.object(telegram_bot, "_get_chat_action_client",
                      return_value=client):
        telegram_bot.send_chat_action(222)  # must not raise
