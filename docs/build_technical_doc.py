"""
Render the developer-facing technical documentation PDF.

Reads markdown chapters from `docs/content/technical/*.md` in the order
listed in CHAPTERS, embeds screenshots/diagrams from `docs/assets/`, and
writes `docs/output/Catalyst_Legal_AI_Technical_Documentation.pdf`.

Run with:  python docs/build_technical_doc.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from docs.common import render_doc  # noqa: E402


CONTENT_DIR = ROOT / "docs" / "content" / "technical"
ASSETS_DIR = ROOT / "docs" / "assets"
OUTPUT_PATH = ROOT / "docs" / "output" / "Catalyst_Legal_AI_Technical_Documentation.pdf"


CHAPTERS = [
    "01_overview.md",
    "02_architecture.md",
    "03_tech_stack.md",
    "04_repository_layout.md",
    "05_setup_and_run.md",
    "06_configuration.md",
    "07_data_flow.md",
    "08_rag_pipeline.md",
    "09_api_reference.md",
    "10_database_schema.md",
    "11_prompt_library.md",
    "12_extending.md",
    "13_limitations_roadmap.md",
    "14_troubleshooting.md",
]


def main() -> None:
    chapter_paths = [CONTENT_DIR / name for name in CHAPTERS]
    render_doc(
        title="Catalyst Legal AI — Technical Documentation",
        subtitle="A developer handover for the Catalyst Legal AI codebase.",
        chapter_paths=chapter_paths,
        assets_root=ASSETS_DIR,
        output_path=OUTPUT_PATH,
    )
    print(f"Wrote {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
