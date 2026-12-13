import os
import base64
import json
import time
from typing import Dict, Any, List, Optional

try:
    import fitz  # PyMuPDF
except ImportError:
    fitz = None

from openai import OpenAI
from dotenv import load_dotenv

# ── NVIDIA v1.2 prompt tokens (4-token format required) ──────────────────────
# Using <predict_no_text_in_pic> is faster; swap to <predict_text_in_pic>
# if you need text extracted from embedded figures/photos.
NEMOTRON_PROMPT = (
    "</s><s><predict_bbox><predict_classes><output_markdown><predict_no_text_in_pic>"
)
NVIDIA_BASE_URL = "https://integrate.api.nvidia.com/v1"
MODEL_NAME = os.environ.get("NVIDIA_MODEL", "nvidia/nemotron-3.5-super-vl-120b-a12b")
MAX_TOKENS = 4096   # NVIDIA recommended max for dense pages
RENDER_DPI = 250    # 250 DPI → ~2065×1476 for A4, within model's 1664×2048 bounds
MAX_RETRIES = 3


def _get_client() -> OpenAI:
    load_dotenv()
    api_key = os.environ.get("NVIDIA_API_KEY")
    if not api_key:
        raise ValueError("NVIDIA_API_KEY not set in environment")
    return OpenAI(base_url=NVIDIA_BASE_URL, api_key=api_key)


def _page_to_base64(pdf_path: str, page_num: int) -> str:
    """Render a PDF page to JPEG at RENDER_DPI and return base64 string."""
    doc = fitz.open(pdf_path)
    if page_num >= len(doc):
        raise ValueError(f"Page {page_num} out of bounds (doc has {len(doc)} pages)")
    page = doc.load_page(page_num)
    mat = fitz.Matrix(RENDER_DPI / 72, RENDER_DPI / 72)
    pix = page.get_pixmap(matrix=mat, colorspace=fitz.csRGB)
    img_bytes = pix.tobytes("jpeg")
    doc.close()
    return base64.b64encode(img_bytes).decode("utf-8")


def _parse_output(raw: str) -> str:
    """
    Convert Nemotron-Parse structured output to clean plain text.
    The model returns JSON blocks with bbox/class/text fields.
    We extract text in reading order, preserving markdown formatting.
    """
    try:
        blocks = json.loads(raw)
        texts: List[str] = []
        pages = blocks if isinstance(blocks[0], list) else [blocks]
        for page_blocks in pages:
            for block in page_blocks:
                text = block.get("text", "").strip()
                cls = block.get("type", "")
                if not text:
                    continue
                # Preserve structure: headers stay as markdown headings
                if cls in ("Title",):
                    texts.append(f"# {text}")
                elif cls in ("Section-header",):
                    texts.append(f"## {text}")
                elif cls in ("Caption",):
                    texts.append(f"*{text}*")
                else:
                    texts.append(text)
        return "\n\n".join(texts)
    except (json.JSONDecodeError, TypeError, IndexError):
        return raw  # fallback: return raw if unparseable


def _call_api_with_retry(client: OpenAI, b64_img: str, mode: str = "markdown_bbox") -> str:
    """OCR one page image with the NVIDIA vision model."""
    last_error = None
    for attempt in range(MAX_RETRIES):
        try:
            response = client.chat.completions.create(
                model=MODEL_NAME,
                messages=[{
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "Extract all text from this document page exactly as written, preserving reading order, numbers and tables. Return only the extracted text."},
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64_img}"}},
                    ],
                }],
                max_tokens=MAX_TOKENS,
                temperature=0.0,
            )
            return response.choices[0].message.content or ""
        except Exception as e:
            last_error = e
            if attempt < MAX_RETRIES - 1:
                time.sleep(2 ** attempt)
    raise RuntimeError(f"NVIDIA API failed after {MAX_RETRIES} attempts: {last_error}")


def run(input_data: Dict[str, Any]) -> Dict[str, Any]:
    """
    Extract text from a PDF using NVIDIA Nemotron-Parse v1.2.

    input_data keys:
      filepath (str)  — path to PDF, e.g. "uploads/invoice.pdf"
      pages    (list) — optional list of page numbers (0-indexed). Default: all pages.
      raw      (bool) — if True, return raw JSON output without parsing. Default: False.
    """
    if fitz is None:
        return {"status": "failed", "error": "PyMuPDF not installed. Run: pip install pymupdf"}

    filepath = input_data.get("filepath")
    if not filepath or not os.path.exists(filepath):
        return {"status": "failed", "error": f"File not found: {filepath}"}

    # Determine which pages to process
    try:
        doc = fitz.open(filepath)
        total_pages = len(doc)
        doc.close()
    except Exception as e:
        return {"status": "failed", "error": f"Could not open PDF: {e}"}

    requested_pages: Optional[List[int]] = input_data.get("pages")
    pages_to_process = requested_pages if requested_pages is not None else list(range(total_pages))
    return_raw = input_data.get("raw", False)
    mode = input_data.get("mode", "markdown_bbox")

    # Digital PDFs carry a text layer — read it directly, no OCR needed.
    try:
        doc = fitz.open(filepath)
        layer_text = []
        for page_num in pages_to_process:
            t = doc.load_page(page_num).get_text().strip()
            if len(t) >= 40:
                layer_text.append(f"--- Page {page_num + 1} ---\n{t}")
        doc.close()
        if layer_text and len(layer_text) == len(pages_to_process):
            return {"status": "success", "text": "\n\n".join(layer_text),
                    "pages_processed": len(layer_text), "total_pages": total_pages,
                    "errors": None}
    except Exception:
        pass

    try:
        client = _get_client()
    except ValueError as e:
        return {"status": "failed", "error": str(e)}

    all_text: List[str] = []
    errors: List[str] = []

    for page_num in pages_to_process:
        try:
            b64_img = _page_to_base64(filepath, page_num)
            raw_output = _call_api_with_retry(client, b64_img, mode=mode)
            page_text = raw_output if return_raw else _parse_output(raw_output)
            all_text.append(f"--- Page {page_num + 1} ---\n{page_text}")
        except Exception as e:
            errors.append(f"Page {page_num}: {e}")

    if not all_text and errors:
        return {"status": "failed", "error": "; ".join(errors)}

    return {
        "status": "success",
        "text": "\n\n".join(all_text),
        "pages_processed": len(all_text),
        "total_pages": total_pages,
        "errors": errors or None,
    }
