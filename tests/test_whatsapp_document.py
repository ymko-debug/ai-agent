"""WhatsApp document flow + parked-feature tests.

Everything external is mocked: Meta Graph API download, NVIDIA OCR,
LLM summarisation, DB history, and the WhatsApp send. No live keys,
no database, no network.
"""
import asyncio
import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import whatsapp
from core import agent as agent_mod


# ── Parsing ───────────────────────────────────────────────────────────────────

def test_parse_document_message():
    msg = {
        "from": "380501234567",
        "type": "document",
        "document": {
            "id": "media-123",
            "filename": "contract.pdf",
            "caption": "Який тут дедлайн?",
            "mime_type": "application/pdf",
        },
    }
    parsed = whatsapp.parse_incoming_message(msg)
    assert parsed["type"] == "document"
    assert parsed["media_id"] == "media-123"
    assert parsed["filename"] == "contract.pdf"
    assert parsed["caption"] == "Який тут дедлайн?"
    assert parsed["mime_type"] == "application/pdf"


def test_parse_image_and_text_messages():
    img = whatsapp.parse_incoming_message(
        {"from": "1", "type": "image",
         "image": {"id": "img-1", "caption": "дивись", "mime_type": "image/jpeg"}}
    )
    assert img["media_id"] == "img-1" and img["caption"] == "дивись"

    txt = whatsapp.parse_incoming_message(
        {"from": "1", "type": "text", "text": {"body": "привіт"}}
    )
    assert txt["text"] == "привіт"


# ── Media download (Graph API mocked) ─────────────────────────────────────────

def test_download_media_two_step_and_safe_name(tmp_path):
    meta_resp = MagicMock()
    meta_resp.json.return_value = {"url": "https://lookaside.example/file.pdf"}
    meta_resp.raise_for_status.return_value = None
    file_resp = MagicMock()
    file_resp.content = b"%PDF-fake-bytes"
    file_resp.raise_for_status.return_value = None

    client = MagicMock()
    client.get.side_effect = [meta_resp, file_resp]
    client.__enter__.return_value = client
    client.__exit__.return_value = False

    with patch.object(whatsapp.httpx, "Client", return_value=client), \
         patch.object(whatsapp, "WA_TOKEN", "test-token"):
        dest = whatsapp.download_whatsapp_media(
            "media-123", filename="../../evil.pdf", upload_dir=tmp_path
        )

    # Saved inside upload_dir despite traversal attempt in the filename
    assert dest.parent == tmp_path
    assert dest.name.endswith("_evil.pdf")
    assert dest.read_bytes() == b"%PDF-fake-bytes"

    # Both Graph calls carried the bearer token; first resolved the media id
    first_call, second_call = client.get.call_args_list
    assert "graph.facebook.com/v21.0/media-123" in first_call.args[0]
    assert second_call.args[0] == "https://lookaside.example/file.pdf"
    for call in (first_call, second_call):
        assert call.kwargs["headers"]["Authorization"] == "Bearer test-token"


# ── Document flow ─────────────────────────────────────────────────────────────

def _run_document(**overrides):
    """Run process_document_and_reply with all externals mocked."""
    mocks = {
        "download": MagicMock(return_value=Path("uploads/x_contract.pdf")),
        "ocr": MagicMock(return_value={
            "status": "success",
            "text": "Договір. Дедлайн: 20 грудня 2026. Сума: 500 євро.",
        }),
        "llm": MagicMock(return_value=("Дедлайн — 20 грудня 2026, сума 500 євро.",
                                      "NVIDIA-Nemotron")),
        "send": MagicMock(),
        "save": MagicMock(),
    }
    mocks.update(overrides)
    with patch.object(whatsapp, "download_whatsapp_media", mocks["download"]), \
         patch.object(whatsapp, "_extract_document_text", mocks["ocr"]), \
         patch.object(whatsapp, "route_llm", mocks["llm"]), \
         patch.object(whatsapp, "_send_message_sync", mocks["send"]), \
         patch.object(whatsapp, "save_message", mocks["save"]):
        whatsapp.process_document_and_reply(
            "380501234567", "media-123",
            filename="contract.pdf",
            caption="Який тут дедлайн?",
            mime_type="application/pdf",
        )
    return mocks


def test_document_flow_success_with_caption_instruction():
    mocks = _run_document()
    mocks["download"].assert_called_once()
    mocks["ocr"].assert_called_once()
    # Caption is passed to the LLM as the user's instruction
    prompt = mocks["llm"].call_args.args[0][0]["content"]
    assert "Який тут дедлайн?" in prompt
    assert "20 грудня 2026" in prompt  # OCR text included
    assert mocks["llm"].call_args.kwargs["task_type"] == "synthesis"
    # Exact reply sent back
    sent_texts = [c.args[1] for c in mocks["send"].call_args_list]
    assert sent_texts == ["Дедлайн — 20 грудня 2026, сума 500 євро."]


def test_document_flow_ocr_failure_replies_honestly():
    mocks = _run_document(
        ocr=MagicMock(return_value={"status": "failed",
                                    "error": "PyMuPDF not installed"})
    )
    mocks["llm"].assert_not_called()  # never summarise unread content
    sent = mocks["send"].call_args.args[1]
    assert "не змогла прочитати" in sent


def test_document_flow_download_failure_replies():
    mocks = _run_document(
        download=MagicMock(side_effect=RuntimeError("Graph API 404"))
    )
    mocks["ocr"].assert_not_called()
    sent = mocks["send"].call_args.args[1]
    assert "Не вдалося завантажити" in sent


def test_non_pdf_document_not_downloaded():
    with patch.object(whatsapp, "download_whatsapp_media") as download, \
         patch.object(whatsapp, "_send_message_sync") as send:
        whatsapp.process_document_and_reply(
            "380501234567", "media-9",
            filename="notes.docx",
            mime_type="application/vnd.openxmlformats-officedocument"
                      ".wordprocessingml.document",
        )
    download.assert_not_called()
    assert "тільки PDF" in send.call_args.args[1]


def test_image_reply_is_honest_not_wired():
    with patch.object(whatsapp, "_send_message_sync") as send, \
         patch.object(whatsapp, "process_user_message") as agent:
        whatsapp.process_image_and_reply("380501234567", caption="дивись")
    agent.assert_not_called()
    assert "ще не підключена" in send.call_args.args[1]


# ── Webhook dispatch: non-text never reaches the agent as empty text ─────────

class _FakeRequest:
    def __init__(self, payload):
        self._payload = payload
        self.headers = {"X-Hub-Signature-256": "sha256=whatever"}

    async def body(self):
        return json.dumps(self._payload).encode()

    async def json(self):
        return self._payload


def _webhook_payload(msg):
    return {"entry": [{"changes": [{"value": {"messages": [msg]}}]}]}


def _dispatch(msg):
    from fastapi import BackgroundTasks

    whatsapp._seen_ids.clear()
    bg = BackgroundTasks()
    with patch.object(whatsapp, "WA_TOKEN", "t"), \
         patch.object(whatsapp, "WA_PHONE_ID", "p"), \
         patch.object(whatsapp, "WA_APP_SECRET", "s"), \
         patch.object(whatsapp, "WA_VERIFY_TOKEN", "v"), \
         patch.object(whatsapp, "_verify_signature", return_value=True):
        resp = asyncio.run(
            whatsapp.receive_message(_FakeRequest(_webhook_payload(msg)), bg)
        )
    assert resp.status_code == 200
    return [(t.func, t.args) for t in bg.tasks]


def test_webhook_document_queues_document_handler():
    tasks = _dispatch({
        "from": "380501234567", "id": "wamid.doc1", "type": "document",
        "document": {"id": "media-123", "filename": "contract.pdf",
                     "caption": "дедлайн?", "mime_type": "application/pdf"},
    })
    assert tasks == [(
        whatsapp.process_document_and_reply,
        ("380501234567", "media-123", "contract.pdf", "дедлайн?",
         "application/pdf"),
    )]


def test_webhook_image_and_audio_do_not_reach_agent():
    img_tasks = _dispatch({
        "from": "380501234567", "id": "wamid.img1", "type": "image",
        "image": {"id": "img-1", "caption": "", "mime_type": "image/jpeg"},
    })
    assert img_tasks[0][0] is whatsapp.process_image_and_reply

    audio_tasks = _dispatch({
        "from": "380501234567", "id": "wamid.aud1", "type": "audio",
        "audio": {"id": "aud-1", "mime_type": "audio/ogg"},
    })
    assert audio_tasks[0][0] is whatsapp.process_unsupported_and_reply


def test_webhook_text_still_reaches_agent():
    tasks = _dispatch({
        "from": "380501234567", "id": "wamid.txt1", "type": "text",
        "text": {"body": "привіт"},
    })
    assert tasks == [(whatsapp.process_and_reply, ("380501234567", "привіт"))]


# ── Parked features ───────────────────────────────────────────────────────────

def test_parked_leads_add_skill_registration():
    for prompt, flag in [
        ("/leads niche=galleries location=Vienna", "ENABLE_LEADS"),
        ("/add_skill my_skill", "ENABLE_META_SKILLS"),
        ("register me on example.com", "ENABLE_REGISTRATION"),
    ]:
        result = agent_mod.process_user_message(prompt, session_id="test-parked")
        assert "disabled" in result["answer"]
        assert flag in result["answer"]


def test_parked_tools_in_dispatcher_and_actions_list():
    assert agent_mod.dispatch_tool(
        "create_skill", {"skill_name": "x"}, "s")["success"] is False
    assert agent_mod.dispatch_tool(
        "run_skill", {"skill_name": "rank_galleries", "input_data": {}}, "s"
    )["success"] is False
    assert agent_mod.dispatch_tool(
        "run_skill", {"skill_name": "register_on_website", "input_data": {}}, "s"
    )["success"] is False

    actions = agent_mod.build_actions_list()
    assert "create_skill" not in actions
    assert "rank_galleries" not in actions
    assert "register_on_website" not in actions
    assert "pdfocrnvidia" in actions  # kept feature still advertised


def test_system_prompt_has_her_rules_not_autonomy():
    from core.config import SYSTEM_PROMPT

    assert "Never ask the user for permission" not in SYSTEM_PROMPT
    assert "execute it immediately" not in SYSTEM_PROMPT
    assert "Confirm with the user before any consequential" in SYSTEM_PROMPT
    assert "Never invent facts" in SYSTEM_PROMPT
