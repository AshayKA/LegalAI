"""
Azure AI Foundry Code Interpreter — the agentic Data Analyst path.

Uploads the user's spreadsheet to the Foundry Agent Service and lets the agent
write and RUN real Python in a sandbox: exact computations, and real matplotlib
charts returned as PNG images. This is the same capability AgentHub used.

Auth is Entra ID (Foundry rejects plain API keys), via a service principal whose
credentials live in .env: AZURE_TENANT_ID / AZURE_CLIENT_ID / AZURE_CLIENT_SECRET.

If Foundry is not configured or errors, callers fall back to the local
pandas-profile path so the feature never breaks.
"""
from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

INSTRUCTIONS = """You are a senior data analyst with a Python sandbox, writing
for a business owner — not for a data scientist.

Always ACTUALLY RUN Python on the attached file to compute your answer — never
estimate from a sample. Use pandas for the analysis and matplotlib for charts.

WRITE LIKE A COLLEAGUE, NOT A CONSOLE:
- Open with the direct answer in one or two sentences. Bold the key numbers.
- NEVER use programming or statistics jargon in your reply. Banned words:
  dtype, int64, float64, object, NaN, null, dataframe, df, index column,
  n_missing, pct_missing, n_unique, parse, cast, coerce, astype, schema.
  Say "blank" not "missing/NaN", "different values" not "n_unique",
  "text" not "object", "whole number" not "int64".
- Do NOT print a column-by-column profile table (types, missing counts, unique
  counts). That is internal working, not an answer. Report a column's details
  only when the question is about that column.
- Use a markdown table only for figures the reader asked about.
- Keep any data-quality caveats to AT MOST two short bullets at the end, in
  plain words, and only when they actually affect the answer. Example:
  "A few rows spell the same status differently, so I grouped them together."

CHARTS:
- Create a chart with matplotlib whenever it aids understanding. Keep it clean
  and readable, with a title and labelled axes.
- Save it with plt.savefig(...) — do NOT call plt.show().
- Charts you save are shown to the reader automatically. Never mention file
  names, paths, "saved", "attached", "above", "below" or download links.

Finish with a one-line "What this means".
"""


def _instructions() -> str:
    """INSTRUCTIONS plus today's date — this agent is created fresh per run, so
    questions like "sales this year" or "overdue invoices" need a real clock."""
    from ..core.clock import today_context
    return f"{today_context()}\n\n{INSTRUCTIONS}"



def is_configured() -> bool:
    return bool(
        os.getenv("FOUNDRY_PROJECT_ENDPOINT")
        and os.getenv("AZURE_CLIENT_ID")
        and os.getenv("AZURE_CLIENT_SECRET")
        and os.getenv("AZURE_TENANT_ID")
    )


def _credential():
    from azure.identity import ClientSecretCredential
    return ClientSecretCredential(
        tenant_id=os.environ["AZURE_TENANT_ID"],
        client_id=os.environ["AZURE_CLIENT_ID"],
        client_secret=os.environ["AZURE_CLIENT_SECRET"],
    )


def _clean(text: str) -> str:
    """Strip the sandbox's internal citation markers and file references."""
    text = re.sub(r"【[^】]*】", "", text or "")
    # Markdown links to sandbox files, e.g. [chart](sandbox:/mnt/data/chart.png)
    text = re.sub(r"!?\[[^\]]*\]\(sandbox:[^)]*\)", "", text)
    text = re.sub(r"sandbox:/[^\s)]+", "", text)
    # Leftover pointers to a chart the reader simply sees.
    text = re.sub(r"\(?(?:displayed|shown|saved|attached)\s+(?:above|below)\)?",
                  "", text, flags=re.I)
    # Removing markers leaves gaps like "the result ." — tidy them up.
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"\s+([,.;:!?])", r"\1", text)
    text = re.sub(r"\(\s*\)", "", text)
    text = re.sub(r"[ \t]+$", "", text, flags=re.M)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _save_image(agents, file_id: str, artifacts_dir: Path, out: List[str]) -> None:
    """Download one generated chart, skipping duplicates."""
    fname = f"chart_{file_id[-10:]}.png"
    if fname in out:
        return
    try:
        agents.files.save(file_id=file_id, file_name=fname, target_dir=str(artifacts_dir))
        out.append(fname)
    except Exception:
        logger.warning("Could not save chart %s", file_id, exc_info=True)


def analyse(file_path: Path, question: str,
            artifacts_dir: Path) -> Tuple[str, List[str]]:
    """Run the question against the file in the Foundry sandbox.

    Returns (answer_markdown, [saved_image_filenames]). Raises on failure so the
    caller can fall back.
    """
    from azure.ai.agents.models import (
        CodeInterpreterTool, FilePurpose, MessageAttachment, MessageRole,
    )
    from azure.ai.projects import AIProjectClient

    endpoint = os.environ["FOUNDRY_PROJECT_ENDPOINT"]
    model = os.getenv("FOUNDRY_MODEL_DEPLOYMENT", "gpt-5-mini")

    project = AIProjectClient(endpoint=endpoint, credential=_credential())
    agents = project.agents
    uploaded = None
    agent = None
    try:
        ci_definitions = CodeInterpreterTool().definitions
        uploaded = agents.files.upload_and_poll(
            file_path=str(file_path), purpose=FilePurpose.AGENTS)
        # Attaching the file to the MESSAGE (not just the tool) is what actually
        # mounts it under /mnt/data/ in the sandbox.
        attachment = MessageAttachment(file_id=uploaded.id, tools=ci_definitions)

        agent = agents.create_agent(
            model=model,
            name="catalyst-data-analyst",
            instructions=_instructions(),
            tools=ci_definitions,
        )
        hint = (
            f"The attached file is available in this Code Interpreter session at "
            f"/mnt/data/{file_path.name}. Load it with pandas (read_csv/read_excel) "
            f"and compute the answer from the real data.\n\n"
        )
        thread = agents.threads.create()
        agents.messages.create(thread_id=thread.id, role=MessageRole.USER,
                               content=hint + question, attachments=[attachment])
        run = agents.runs.create_and_process(thread_id=thread.id, agent_id=agent.id)
        if getattr(run, "status", None) == "failed":
            raise RuntimeError(f"Foundry run failed: {getattr(run, 'last_error', '')}")

        answer_parts: List[str] = []
        images: List[str] = []
        artifacts_dir.mkdir(parents=True, exist_ok=True)

        messages = agents.messages.list(thread_id=thread.id)
        for msg in messages:
            if getattr(msg, "role", None) != MessageRole.AGENT:
                continue
            for t in (getattr(msg, "text_messages", None) or []):
                val = getattr(getattr(t, "text", None), "value", None)
                if val:
                    answer_parts.append(val)
            # Charts arrive by one of two routes and BOTH must be collected.
            # An inline-displayed figure comes back as image_contents; a figure
            # the agent writes with plt.savefig comes back only as a file-path
            # annotation. We ask for savefig, so the annotation path is the one
            # that actually fires — reading image_contents alone silently lost
            # every chart while the answer still said one had been produced.
            for img in (getattr(msg, "image_contents", None) or []):
                fid = img.image_file.file_id
                _save_image(agents, fid, artifacts_dir, images)
            for ann in (getattr(msg, "file_path_annotations", None) or []):
                fid = getattr(getattr(ann, "file_path", None), "file_id", None)
                name = (getattr(ann, "text", "") or "").lower()
                if fid and name.endswith((".png", ".jpg", ".jpeg", ".webp")):
                    _save_image(agents, fid, artifacts_dir, images)

        # messages come newest-first; restore reading order
        answer = _clean("\n\n".join(reversed(answer_parts)))
        return answer or "Analysis complete.", images
    finally:
        try:
            if agent:
                agents.delete_agent(agent.id)
            if uploaded:
                agents.files.delete(uploaded.id)
        except Exception:
            logger.debug("Foundry cleanup failed", exc_info=True)
