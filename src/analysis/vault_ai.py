"""
Vault intake — clean up captured photos, then let the AI file them.

This is the "Level 2" half of the intake: everything that can be worked out
locally (hash, size, page count, text extraction, OCR routing, duplicate check)
happens first in `storage/vault_extract.py` and costs nothing. The model is
called once per document, only to name it, choose a folder and pull metadata.

Enhancement uses Pillow only (auto-contrast) so the server needs no extra native
dependencies. Perspective/skew correction is deliberately left to the vision
model, which reads angled pages well.
"""
from __future__ import annotations

import io
import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

CLASSIFY_PROMPT = """You are a records clerk filing a document for an Indian law firm.
From the document's text, produce filing metadata.

Return ONLY this JSON:
{"doc_type":"Rental Agreement|Sale Deed|Court Order|Aadhaar|PAN|Invoice|Certificate|Contract|Offer Letter|Notice|Receipt|Report|Presentation|Spreadsheet|Other",
 "title":"short descriptive name for the file, e.g. 'Property Agreement - ABC Pvt Ltd - 2026'",
 "folder":"folder PATH, most general first, at most 3 levels, e.g. 'ABC Pvt Ltd/Property Documents/Agreements'",
 "client":"the client or main organisation this belongs to, else ''",
 "parties":["names of people/organisations involved"],
 "doc_number":"registration/invoice/ID number if present, else ''",
 "case_number":"court case number if present, else ''",
 "property_number":"survey/plot/property number if present, else ''",
 "amount":"the main monetary value as written, e.g. '₹25,00,000', else ''",
 "address":"the main address in the document, else ''",
 "court":"court name if present, else ''",
 "issuer":"who issued/authored it, else ''",
 "issue_date":"YYYY-MM-DD or ''",
 "expiry_date":"YYYY-MM-DD or ''",
 "keywords":["5-10 searchable terms"],
 "tags":["2-4 short tags"],
 "language":"English|Kannada|Hindi|Mixed|Other"}

RULES:
- Use ONLY what the document actually says; never invent names, numbers or dates.
- The TITLE replaces meaningless filenames like IMG_1234.jpg. Make it specific
  enough that a person can recognise the document from the title alone.
- The FOLDER must be driven by the document's CONTENT, not its filename.
  Prefer an EXISTING folder from the list below when the document belongs there.
  Only invent a new path when nothing existing fits; name it after the content
  (the client/company, then the category), so similar documents group together.
- Dates MUST be YYYY-MM-DD. If a date is partial or absent, use "".
- expiry_date: only for things that genuinely expire (lease end, licence or
  insurance renewal, agreement end date, card validity). Otherwise "".

EXISTING FOLDERS (reuse one of these when it fits):
__FOLDERS__"""

_STR_FIELDS = ("doc_type", "title", "folder", "client", "doc_number", "case_number",
               "property_number", "amount", "address", "court", "issuer",
               "issue_date", "expiry_date", "language")
_LIST_FIELDS = ("parties", "keywords", "tags")


def enhance_image(data: bytes) -> bytes:
    """Gently tidy a phone photo for STORAGE only.

    IMPORTANT: never run this before OCR. Measured on a shadowed test photo,
    aggressive shadow-removal/sharpening dropped field accuracy from 4/4 to 0/4 —
    it eats the fine detail that distinguishes digits (2026 -> 2020). The vision
    model copes with shadows and skew on its own, so text is always read from the
    ORIGINAL pixels; this only makes the archived copy easier on the eye.
    """
    try:
        from PIL import Image, ImageOps
        img = Image.open(io.BytesIO(data))
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        out = ImageOps.autocontrast(img, cutoff=0.5)   # light touch only
        buf = io.BytesIO()
        out.save(buf, format="JPEG", quality=92)
        return buf.getvalue()
    except Exception:
        logger.warning("Image tidy-up failed — using the original", exc_info=True)
        return data


def images_to_pdf(images: List[bytes]) -> bytes:
    from PIL import Image
    pages = []
    for b in images:
        im = Image.open(io.BytesIO(b))
        pages.append(im.convert("RGB") if im.mode != "RGB" else im)
    buf = io.BytesIO()
    pages[0].save(buf, format="PDF", save_all=True, append_images=pages[1:])
    return buf.getvalue()


def classify(text: str, folders: Optional[List[str]] = None) -> Dict[str, Any]:
    """Ask the model to file the document. Returns {} if the call fails, and the
    caller falls back to `local_meta` — a failed AI call must never lose a file."""
    from ..core.llm import get_llm
    if not (text or "").strip():
        return {}
    listing = "\n".join("- " + f for f in (folders or [])[:60]) or "- (none yet)"
    try:
        out = get_llm().complete_json(
            [{"role": "system", "content": CLASSIFY_PROMPT.replace("__FOLDERS__", listing)},
             {"role": "user", "content": text[:24000]}],
            max_tokens=1500, temperature=0.0,
        )
    except Exception:
        logger.exception("Vault classification failed")
        return {}
    for k in _LIST_FIELDS:
        if not isinstance(out.get(k), list):
            out[k] = []
        out[k] = [str(x) for x in out[k] if str(x).strip()][:10]
    for k in _STR_FIELDS:
        if not isinstance(out.get(k), str):
            out[k] = ""
    if folders and out.get("folder"):
        out["folder_source"] = "ai" if out["folder"] not in folders else "existing"
    return out


def local_meta(filename: str, text: str, kind: str = "document") -> Dict[str, Any]:
    """Filing metadata worked out WITHOUT the AI.

    Used when the model is unavailable or the document carries no text, so a file
    is still indexed and searchable with a sensible name rather than silently
    failing (brief §14). Falls back to the first meaningful line of the document,
    then to a tidied version of the original filename.
    """
    stem = Path(filename or "document").stem
    title = ""
    for line in (text or "").splitlines():
        s = line.strip(" -—:•\t")
        if 8 <= len(s) <= 120 and not s.lower().startswith("--- slide"):
            title = s
            break
    if not title:
        # "IMG_20260822" / "scan-0001" carry no meaning — say so plainly.
        pretty = re.sub(r"[_\-]+", " ", stem).strip()
        generic = re.fullmatch(r"(img|image|scan|doc|document|photo|file|new)\s*[\d\s]*",
                               pretty, re.I)
        title = "Untitled document" if generic else pretty[:120]
    return {
        "title": title[:120] or "Untitled document",
        "doc_type": {"slides": "Presentation", "sheet": "Spreadsheet",
                     "image": "Scanned document"}.get(kind, "Document"),
        "folder": "Other",
        "keywords": [], "tags": [], "parties": [],
    }


def safe_filename(title: str, ext: str = ".pdf") -> str:
    s = re.sub(r"[^\w\s.-]", "", title or "document").strip()
    s = re.sub(r"\s+", " ", s)
    s = s[:120] or "document"
    return s + (ext if not s.lower().endswith(ext.lower()) else "")
