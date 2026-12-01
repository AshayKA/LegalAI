"""
Dataset profiling for the Data Analyst feature.

Reads an uploaded spreadsheet and produces a compact text "profile" (schema,
sample rows, summary statistics) that the AI reasons over. Sending a profile
rather than the whole file keeps answers fast and cheap, and works for files far
larger than a model context.

The CSV reader is deliberately defensive: exported CRM/recruitment files are
often UTF-16 or Latin-1 and tab/semicolon separated.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

SUPPORTED_DATA_EXT = {".csv", ".xlsx", ".xls", ".json", ".tsv", ".txt"}
MAX_PREVIEW_ROWS = 8
MAX_COLS = 60
FULL_DATA_MAX_ROWS = 400        # send the whole table below this size


def _aggregates(df) -> str:
    """Pre-computed group totals for big files, so the model can answer
    'which region sold most?' exactly instead of guessing from a sample."""
    import pandas as pd
    out: List[str] = []
    num = [c for c in df.columns if pd.api.types.is_numeric_dtype(df[c])][:6]
    cat = [c for c in df.columns
           if not pd.api.types.is_numeric_dtype(df[c]) and df[c].nunique(dropna=True) <= 40][:5]
    for c in cat:
        try:
            vc = df[c].value_counts(dropna=True).head(15)
            out.append(f"Counts by {c}:\n{vc.to_markdown()}")
        except Exception:
            continue
        for n in num[:3]:
            try:
                g = df.groupby(c)[n].sum().sort_values(ascending=False).head(15)
                out.append(f"Total {n} by {c}:\n{g.to_markdown()}")
            except Exception:
                continue
    if num:
        try:
            totals = df[num].sum().to_frame("total")
            out.append(f"Column totals:\n{totals.to_markdown()}")
        except Exception:
            pass
    return "\n\n".join(out) if out else ""


def _read_csv_robust(path: Path):
    """Read a CSV whose encoding and delimiter are unknown."""
    import pandas as pd

    encoding = "utf-8"
    try:
        from charset_normalizer import from_path
        best = from_path(str(path)).best()
        if best and best.encoding:
            encoding = best.encoding
    except Exception:
        pass

    for enc in [encoding, "utf-8-sig", "utf-16", "utf-8", "latin-1"]:
        try:
            with open(path, "r", encoding=enc, newline="") as fh:
                sample = [fh.readline() for _ in range(30)]
            sample = [ln for ln in sample if ln.strip()]
            if not sample:
                continue
            # Sniff over a BLOCK of lines, not just the first one: real exports
            # often open with a title row ("Service Issue Tracker") that contains
            # no delimiter at all, which would otherwise make the whole file
            # parse as a single column.
            def score(d):
                counts = [ln.count(d) for ln in sample]
                body = [c for c in counts if c]
                if not body:
                    return 0
                modal = max(set(body), key=body.count)
                return modal * body.count(modal)
            delim = max([",", "\t", ";", "|"], key=score)
            if score(delim) == 0:
                delim = ","
            # The header is the first line that has the table's usual number of
            # fields; anything above it is a title/blank and must be skipped.
            counts = [ln.count(delim) for ln in sample]
            body = [c for c in counts if c]
            skip = 0
            if body:
                modal = max(set(body), key=body.count)
                for i, c in enumerate(counts):
                    if c == modal:
                        skip = i
                        break
            return pd.read_csv(path, encoding=enc, sep=delim, engine="python",
                               skiprows=skip)
        except Exception:
            continue
    return pd.read_csv(path, encoding="latin-1", engine="python", on_bad_lines="skip")


def _promote_header(df):
    """Real-world sheets often open with a title and a blank line before the
    actual column names, which makes pandas read one nonsense column. Find the
    first row that looks like a header and promote it."""
    import pandas as pd
    cols = [str(c) for c in df.columns]
    unnamed = sum(1 for c in cols if c.startswith("Unnamed:") or c.strip() == "")
    # A genuine header row has several distinct, non-empty, mostly-text cells.
    if len(cols) > 1 and unnamed <= len(cols) / 2:
        return df
    for i in range(min(len(df), 8)):
        row = df.iloc[i]
        vals = [str(v).strip() for v in row if str(v).strip() and str(v) != "nan"]
        if len(vals) >= max(2, int(len(df.columns) * 0.6)) and len(set(vals)) == len(vals):
            out = df.iloc[i + 1:].reset_index(drop=True)
            out.columns = [str(v).strip() if str(v).strip() and str(v) != "nan"
                           else f"Column {j + 1}" for j, v in enumerate(row)]
            return out.dropna(how="all").reset_index(drop=True)
    return df


def load_dataframe(path: Path):
    """Load a spreadsheet into a DataFrame, or raise ValueError."""
    ext = path.suffix.lower()
    import pandas as pd
    if ext in (".csv", ".tsv", ".txt"):
        return _promote_header(_read_csv_robust(path))
    if ext in (".xlsx", ".xls"):
        return _promote_header(pd.read_excel(path))
    if ext == ".json":
        with open(path, "r", encoding="utf-8") as fh:
            obj = json.load(fh)
        if isinstance(obj, list):
            return pd.json_normalize(obj)
        return pd.json_normalize([obj])
    raise ValueError(f"Unsupported data file type: {ext}")


def profile_dataframe(df, name: str = "dataset") -> Dict[str, Any]:
    """Build the profile the model reasons over, plus preview data for the UI."""
    cols = [str(c) for c in df.columns][:MAX_COLS]
    preview_df = df.head(MAX_PREVIEW_ROWS)

    try:
        stats = df.describe(include="all").transpose().head(25).to_markdown()
    except Exception:
        stats = "(summary statistics unavailable)"
    try:
        preview_md = preview_df.to_markdown(index=False)
    except Exception:
        preview_md = preview_df.to_string(index=False)

    dtypes = ", ".join(f"{c}: {str(df[c].dtype)}" for c in df.columns[:MAX_COLS])

    # Small datasets fit whole — send every row so answers are exact rather than
    # "estimated from a sample". Larger ones get pre-computed aggregates instead.
    if len(df) <= FULL_DATA_MAX_ROWS and len(df.columns) <= 25:
        try:
            body = f"FULL DATASET (all {len(df)} rows — use these exact values):\n" \
                   f"{df.to_markdown(index=False)}"
        except Exception:
            body = f"Sample rows:\n{preview_md}"
    else:
        body = (f"Sample rows (first {MAX_PREVIEW_ROWS} of {len(df)}):\n{preview_md}\n\n"
                f"{_aggregates(df)}")

    profile_text = (
        f"File: {name}\n"
        f"Rows: {len(df)}, Columns: {len(df.columns)}\n"
        f"Column types: {dtypes}\n\n"
        f"{body}\n\n"
        f"Summary statistics:\n{stats}"
    )

    # JSON-safe preview rows for the on-screen table
    rows: List[List[str]] = []
    for _, r in preview_df.iterrows():
        rows.append(["" if _is_na(v) else str(v) for v in r.tolist()])

    return {
        "name": name,
        "rows": int(len(df)),
        "columns": cols,
        "preview_rows": rows,
        "profile_text": profile_text,
    }


def _is_na(v: Any) -> bool:
    try:
        import pandas as pd
        return bool(pd.isna(v))
    except Exception:
        return v is None


def profile_file(path: Path, name: Optional[str] = None) -> Dict[str, Any]:
    df = load_dataframe(path)
    return profile_dataframe(df, name or path.name)
