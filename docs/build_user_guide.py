"""
Render the user-facing onboarding guide PDF.

Reads markdown chapters from `docs/content/user_guide/*.md` and writes
`docs/output/Catalyst_Legal_AI_User_Guide.pdf`.

Run with:  python docs/build_user_guide.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from docs.common import render_doc  # noqa: E402


CONTENT_DIR = ROOT / "docs" / "content" / "user_guide"
ASSETS_DIR = ROOT / "docs" / "assets"
OUTPUT_PATH = ROOT / "docs" / "output" / "Catalyst_Legal_AI_User_Guide.pdf"


CHAPTERS = [
    "01_welcome.md",
    "02_supported_documents.md",
    "03_first_document_walkthrough.md",
    "04_understanding_report.md",
    "05_ask_ai_chat.md",
    "06_explain_like_15.md",
    "07_pdf_download.md",
    "08_faq.md",
    "09_glossary.md",
]


def main() -> None:
    chapter_paths = [CONTENT_DIR / name for name in CHAPTERS]
    render_doc(
        title="Catalyst Legal AI — User Guide",
        subtitle="Upload. Understand. Decide. A friendly walkthrough.",
        chapter_paths=chapter_paths,
        assets_root=ASSETS_DIR,
        output_path=OUTPUT_PATH,
    )
    print(f"Wrote {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
