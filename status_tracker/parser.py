"""Atom feed parser for status page incident tracking.

Parses the Atom 1.0 feed (e.g. https://status.openai.com/history.atom)
and extracts structured incident data, including:
- Incident ID and title
- Updated timestamp (for change detection)
- Affected components (parsed from HTML content)
- Latest status and message (parsed from HTML content)

Actual incident.io HTML structure (discovered from live feed):

    <b>Status: Resolved</b><br/><br/>
    All impacted services have now fully recovered.<br/><br/>
    <b>Affected components</b>
    <ul>
      <li>Conversations (Operational)</li>
      <li>Chat Completions (Degraded Performance)</li>
    </ul>

The first <b> tag contains "Status: <Label>".
The message text follows after the first <br/><br/> sequence.
Component names are extracted from <li> items under "Affected components".
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from html.parser import HTMLParser
from xml.etree import ElementTree as ET

from .models import FeedEntry, IncidentUpdate

logger = logging.getLogger(__name__)

ATOM_NS = "http://www.w3.org/2005/Atom"


# ---------------------------------------------------------------------------
# HTML content parser  (adapted for actual incident.io Atom feed HTML)
# ---------------------------------------------------------------------------


class _ContentParser(HTMLParser):
    """Extracts status, message, and component names from incident.io HTML.

    Handles two distinct patterns within the HTML:

    1. Status + message block:
           <b>Status: Resolved</b><br/><br/>
           Message text here.<br/><br/>

    2. Affected components block:
           <b>Affected components</b>
           <ul><li>Component Name (Status)</li>...</ul>
    """

    def __init__(self) -> None:
        super().__init__()
        # State tracking
        self._in_b = False
        self._in_li = False
        self._b_count = 0  # how many <b> tags we've seen
        self._after_first_b_br_count = 0  # <br> count after the first </b>
        self._collecting_message = False

        # Accumulated text
        self._first_b_text = ""  # e.g. "Status: Resolved"
        self._message_text = ""  # text after first <b>...</b><br/><br/>
        self._li_items: list[str] = []  # raw <li> contents
        self._current_li = ""

    # ---- HTML event handlers ----------------------------------------

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag == "b":
            self._in_b = True
        elif tag == "br":
            # Count <br> tags that appear after the first </b>
            if self._b_count == 1 and not self._collecting_message:
                self._after_first_b_br_count += 1
                # Two consecutive <br/> after </b> = start of message body
                if self._after_first_b_br_count >= 2:
                    self._collecting_message = True
        elif tag == "li":
            self._in_li = True
            self._current_li = ""

    def handle_endtag(self, tag: str) -> None:
        if tag == "b":
            self._in_b = False
            self._b_count += 1
            # Stop collecting message if we hit a second <b> (e.g. "Affected components")
            if self._b_count > 1:
                self._collecting_message = False
        elif tag == "li":
            self._in_li = False
            item = self._current_li.strip()
            if item:
                self._li_items.append(item)
            self._current_li = ""

    def handle_data(self, data: str) -> None:
        if self._in_b:
            if self._b_count == 0:
                self._first_b_text += data
            # Ignore text in subsequent <b> tags (like "Affected components")
        elif self._in_li:
            self._current_li += data
        elif self._collecting_message:
            self._message_text += data

    # ---- Result extraction ------------------------------------------

    def results(self) -> tuple[str, str, list[str]]:
        """Return (status, message, affected_components)."""
        # Parse "Status: Resolved" → "resolved"
        raw_status = self._first_b_text.strip()
        if ":" in raw_status:
            raw_status = raw_status.split(":", 1)[1].strip()
        status = _normalise_status(raw_status)

        # Strip trailing whitespace from message
        message = self._message_text.strip()
        # Remove trailing <br>-converted blank lines (HTMLParser gives bare text)
        message = re.sub(r"\s{2,}", " ", message).strip()

        # Component names: strip the "(Status)" suffix from each <li>
        components: list[str] = []
        for li in self._li_items:
            # "Conversations (Operational)" → "Conversations"
            name = re.sub(r"\s*\([^)]*\)\s*$", "", li).strip()
            if name:
                components.append(name)

        return status, message, components


def _normalise_status(raw: str) -> str:
    """Map a human-readable status label to a snake_case token."""
    lower = raw.lower()
    if "resolv" in lower:
        return "resolved"
    if "investigat" in lower:
        return "investigating"
    if "identif" in lower:
        return "identified"
    if "monitor" in lower:
        return "monitoring"
    if "postmortem" in lower or "post-mortem" in lower:
        return "postmortem"
    return lower.replace(" ", "_") or "unknown"


def _parse_html_content(html: str) -> tuple[str, str, list[str]]:
    """Parse incident HTML content → (status, message, components).

    Falls back to regex stripping if the HTML parser raises.
    """
    try:
        parser = _ContentParser()
        parser.feed(html)
        return parser.results()
    except Exception as exc:  # pragma: no cover
        logger.debug("HTML parse error: %s", exc)
        plain = re.sub(r"<[^>]+>", " ", html)
        plain = re.sub(r"\s+", " ", plain).strip()
        return "unknown", plain[:300], []


# ---------------------------------------------------------------------------
# Atom XML parser
# ---------------------------------------------------------------------------


def _parse_timestamp(ts_str: str) -> datetime:
    """Parse an ISO 8601 string → timezone-aware datetime."""
    ts_str = ts_str.strip().replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(ts_str)
    except ValueError:
        logger.debug("Could not parse timestamp %r", ts_str)
        return datetime.now(tz=timezone.utc)


def _extract_incident_id(entry_id: str) -> str:
    """Extract the bare ULID from a full incident URL.

    e.g. "https://status.openai.com//incidents/01KJ5J4MPJ199K8XVX6T05X66J"
         → "01KJ5J4MPJ199K8XVX6T05X66J"
    """
    parts = entry_id.rstrip("/").split("/")
    return parts[-1] if parts else entry_id


def parse_atom_feed(xml_text: str) -> list[FeedEntry]:
    """Parse an Atom XML string → list of FeedEntry objects (newest first)."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        logger.error("Failed to parse Atom XML: %s", exc)
        return []

    entries: list[FeedEntry] = []
    for entry_el in root.findall(f"{{{ATOM_NS}}}entry"):
        id_el = entry_el.find(f"{{{ATOM_NS}}}id")
        title_el = entry_el.find(f"{{{ATOM_NS}}}title")
        updated_el = entry_el.find(f"{{{ATOM_NS}}}updated")

        if id_el is None or title_el is None or updated_el is None:
            continue

        incident_id = _extract_incident_id(id_el.text or "")
        title = title_el.text or ""
        updated = _parse_timestamp(updated_el.text or "")

        link_el = entry_el.find(f"{{{ATOM_NS}}}link")
        link = link_el.get("href", "") if link_el is not None else ""

        # Prefer <content> over <summary>
        content_html = ""
        for tag in ("content", "summary"):
            el = entry_el.find(f"{{{ATOM_NS}}}{tag}")
            if el is not None and el.text:
                content_html = el.text
                break

        entries.append(
            FeedEntry(
                incident_id=incident_id,
                title=title,
                updated=updated,
                content_html=content_html,
                link=link,
            )
        )

    return entries


def feed_entry_to_update(
    entry: FeedEntry, page_name: str, is_new: bool
) -> IncidentUpdate:
    """Convert a FeedEntry to an IncidentUpdate by parsing HTML content."""
    status, message, components = _parse_html_content(entry.content_html)

    if not message:
        message = entry.title  # last-resort fallback

    return IncidentUpdate(
        incident_id=entry.incident_id,
        incident_name=entry.title,
        status=status,
        message=message,
        affected_components=components,
        timestamp=entry.updated,
        page_name=page_name,
        is_new=is_new,
    )
