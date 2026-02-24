"""Data models for status page tracking."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class PageConfig:
    """Configuration for a single status page to track."""

    name: str
    feed_url: str
    api_base: str | None = None  # Optional JSON API base for enrichment
    poll_interval: int = 60  # Seconds between polls


@dataclass
class FeedEntry:
    """Raw parsed entry from an Atom/RSS feed."""

    incident_id: str
    title: str
    updated: datetime
    content_html: str  # Raw HTML from <content> tag
    link: str


@dataclass
class IncidentUpdate:
    """A detected incident event ready to be emitted."""

    incident_id: str
    incident_name: str
    status: str  # investigating | identified | monitoring | resolved
    message: str  # Latest update message (plain text)
    affected_components: list[str] = field(default_factory=list)
    timestamp: datetime = field(default_factory=datetime.now)
    page_name: str = ""  # Which provider (e.g. "OpenAI")
    is_new: bool = True  # True = new incident, False = updated incident

    def format(self) -> str:
        """Format the update for console output, matching the assignment example."""
        ts = self.timestamp.strftime("%Y-%m-%d %H:%M:%S")
        components = (
            ", ".join(self.affected_components)
            if self.affected_components
            else "General"
        )
        lines = [
            f"[{ts}] Product: {self.page_name} - {components}",
            f"Status: {self.message or self.incident_name}",
        ]
        return "\n".join(lines)
