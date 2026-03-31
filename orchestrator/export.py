"""
Itinerary export helpers.

Formats supported:
  - Markdown (.md)    — always available
  - iCalendar (.ics)  — always available (stdlib only)
  - PDF (.pdf)        — requires: pip install reportlab
"""

from __future__ import annotations

import re
import textwrap
import uuid
from datetime import datetime, timezone
from pathlib import Path


# ── Markdown ──────────────────────────────────────────────────────────────────

def to_markdown(itinerary_text: str, output_path: Path) -> Path:
    """Write the itinerary text as a markdown file."""
    output_path = Path(output_path)
    output_path.write_text(itinerary_text, encoding="utf-8")
    return output_path


# ── iCalendar ─────────────────────────────────────────────────────────────────

def _ics_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def _fold(line: str) -> str:
    """Fold long lines per RFC 5545 (max 75 octets)."""
    result = []
    while len(line.encode("utf-8")) > 75:
        result.append(line[:75])
        line = " " + line[75:]
    result.append(line)
    return "\r\n".join(result)


def to_ics(itinerary_text: str, output_path: Path) -> Path:
    """
    Parse date mentions from the itinerary and create one all-day VEVENT per day.

    Looks for lines of the form:
        Day 1 — 2026-10-02 or **Day 1 (2026-10-02)**
    Falls back to a single event spanning the whole trip if no dates are found.
    """
    output_path = Path(output_path)
    now = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    # Extract (date, day_text) pairs
    date_pattern = re.compile(r"(\d{4}-\d{2}-\d{2})")
    day_pattern  = re.compile(r"(?i)(day\s+\d+.*?)(?=day\s+\d+|\Z)", re.DOTALL)

    events = []
    for match in day_pattern.finditer(itinerary_text):
        block = match.group(1)
        date_match = date_pattern.search(block)
        if date_match:
            date_str = date_match.group(1).replace("-", "")
            summary  = block.splitlines()[0].strip("# *").strip()
            description = " ".join(block.split())[:500]
            events.append((date_str, summary, description))

    if not events:
        # Fallback: single all-day event
        events = [("20260101", "Travel Itinerary", itinerary_text[:500])]

    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Travel Itinerary Planner//EN",
             "CALSCALE:GREGORIAN", "METHOD:PUBLISH"]

    for date_str, summary, description in events:
        lines += [
            "BEGIN:VEVENT",
            _fold(f"UID:{uuid.uuid4()}@travel-itinerary-planner"),
            f"DTSTAMP:{now}",
            f"DTSTART;VALUE=DATE:{date_str}",
            _fold(f"SUMMARY:{_ics_escape(summary)}"),
            _fold(f"DESCRIPTION:{_ics_escape(description)}"),
            "END:VEVENT",
        ]

    lines.append("END:VCALENDAR")
    output_path.write_text("\r\n".join(lines), encoding="utf-8")
    return output_path


# ── PDF ───────────────────────────────────────────────────────────────────────

def to_pdf(itinerary_text: str, output_path: Path) -> Path:
    """Write the itinerary as a PDF using reportlab.

    Raises ImportError with a helpful message if reportlab is not installed.
    """
    output_path = Path(output_path)
    try:
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
        from reportlab.lib.units import cm
        from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer
    except ImportError as exc:
        raise ImportError("Install 'reportlab' to export PDF: pip install reportlab") from exc

    doc = SimpleDocTemplate(
        str(output_path),
        pagesize=A4,
        leftMargin=2.5 * cm, rightMargin=2.5 * cm,
        topMargin=2.5 * cm, bottomMargin=2.5 * cm,
    )
    styles = getSampleStyleSheet()
    h1 = ParagraphStyle("H1", parent=styles["Heading1"], fontSize=16, spaceAfter=10)
    h2 = ParagraphStyle("H2", parent=styles["Heading2"], fontSize=12, spaceAfter=6)
    body = ParagraphStyle("Body", parent=styles["Normal"], fontSize=10, leading=14, spaceAfter=4)

    story = []
    for line in itinerary_text.splitlines():
        stripped = line.strip()
        if not stripped:
            story.append(Spacer(1, 6))
        elif stripped.startswith("# "):
            story.append(Paragraph(stripped[2:], h1))
        elif stripped.startswith("## "):
            story.append(Paragraph(stripped[3:], h2))
        else:
            # Strip markdown bold/italic markers for plain PDF rendering
            clean = re.sub(r"\*{1,2}(.+?)\*{1,2}", r"\1", stripped)
            story.append(Paragraph(clean, body))

    doc.build(story)
    return output_path


# ── Dispatcher ────────────────────────────────────────────────────────────────

EXPORTERS = {
    "md":  to_markdown,
    "ics": to_ics,
    "pdf": to_pdf,
}


def export_itinerary(itinerary_text: str, output_dir: Path, stem: str = "itinerary") -> list[Path]:
    """Export the itinerary to all supported formats and return the written paths."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    written = []
    for ext, fn in EXPORTERS.items():
        try:
            path = fn(itinerary_text, output_dir / f"{stem}.{ext}")
            written.append(path)
            print(f"  [export] {path}")
        except ImportError as e:
            print(f"  [export] skipped {ext}: {e}")
    return written
