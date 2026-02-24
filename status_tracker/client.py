"""Async HTTP client: feed fetching with conditional requests + JSON API enrichment.

Design:
- Uses ETag / If-Modified-Since headers so the server returns HTTP 304 when
  the feed has not changed → no body transferred, no parsing needed.
- Falls back gracefully on network errors so the tracker keeps running.
- Optionally enriches feed-parsed incidents with cleaner data from the JSON API.
"""

from __future__ import annotations

import logging
from typing import Optional

import httpx

from .models import FeedEntry, IncidentUpdate, PageConfig
from .parser import feed_entry_to_update, parse_atom_feed

# Public re-export so callers can do: from .client import fetch_history
__all__ = ["fetch_feed", "enrich_from_api", "fetch_history"]

logger = logging.getLogger(__name__)

# Returned by fetch_feed when content is available
FetchResult = tuple[str, str, list[FeedEntry]]  # (etag, last_modified, entries)


async def fetch_feed(
    client: httpx.AsyncClient,
    page_config: PageConfig,
    etag: Optional[str] = None,
    last_modified: Optional[str] = None,
) -> Optional[FetchResult]:
    """Fetch the Atom feed using conditional HTTP requests.

    Returns:
        (new_etag, new_last_modified, feed_entries) when content changed, or
        None when the server returned HTTP 304 Not Modified (feed unchanged).
    """
    headers: dict[str, str] = {
        "Accept": "application/atom+xml, application/xml, text/xml, */*",
        "User-Agent": "StatusPageTracker/1.0 (incident monitor)",
    }
    if etag:
        headers["If-None-Match"] = etag
    if last_modified:
        headers["If-Modified-Since"] = last_modified

    try:
        response = await client.get(
            page_config.feed_url,
            headers=headers,
            timeout=15.0,
            follow_redirects=True,
        )

        if response.status_code == 304:
            logger.debug("[%s] Feed unchanged (304)", page_config.name)
            return None

        response.raise_for_status()

        new_etag = response.headers.get("etag", "")
        new_last_modified = response.headers.get("last-modified", "")

        entries = parse_atom_feed(response.text)
        logger.debug("[%s] Feed fetched: %d entries", page_config.name, len(entries))
        return (new_etag, new_last_modified, entries)

    except httpx.HTTPStatusError as exc:
        logger.warning(
            "[%s] HTTP %d fetching feed: %s",
            page_config.name,
            exc.response.status_code,
            exc.request.url,
        )
        return None
    except httpx.RequestError as exc:
        logger.warning("[%s] Network error fetching feed: %s", page_config.name, exc)
        return None


async def enrich_from_api(
    client: httpx.AsyncClient,
    page_config: PageConfig,
    update: IncidentUpdate,
) -> IncidentUpdate:
    """Optionally enrich an IncidentUpdate with data from the JSON API.

    The JSON API provides:
    - Cleaner ``message_string`` (plain text, no HTML) from the latest update
    - Authoritative ``status`` field
    - Confirms the incident name

    We leave ``affected_components`` as-is because the JSON API only has
    component IDs (not names); the Atom feed HTML parsing already gives us names.
    """
    if not page_config.api_base:
        return update

    url = f"{page_config.api_base.rstrip('/')}/incidents/{update.incident_id}"
    try:
        response = await client.get(url, timeout=8.0, follow_redirects=True)
        if response.status_code != 200:
            return update

        data = response.json()
        incident_data = data.get("incident", {})

        # Authoritative incident name
        if incident_data.get("name"):
            update.incident_name = incident_data["name"]

        # Authoritative status
        if incident_data.get("status"):
            update.status = incident_data["status"]

        # Latest update message (plain text) — updates are oldest-first in the API
        updates = incident_data.get("updates", [])
        if updates:
            latest = updates[-1]  # last = most recent
            msg = latest.get("message_string", "").strip()
            if msg:
                update.message = msg

    except Exception as exc:
        logger.debug(
            "[%s] JSON API enrichment failed for %s: %s",
            page_config.name,
            update.incident_id,
            exc,
        )

    return update


async def fetch_history(
    client: httpx.AsyncClient,
    page_config: PageConfig,
) -> list[IncidentUpdate]:
    """Fetch the full incident history from the Atom feed, enriched via the JSON API.

    Returns every entry in the feed as an enriched IncidentUpdate, ordered
    newest-first (the natural order of the Atom feed).  Enrichment is skipped
    when ``page_config.api_base`` is None (i.e. --no-enrich was passed).
    """
    headers: dict[str, str] = {
        "Accept": "application/atom+xml, application/xml, text/xml, */*",
        "User-Agent": "StatusPageTracker/1.0 (incident monitor)",
    }

    try:
        response = await client.get(
            page_config.feed_url,
            headers=headers,
            timeout=15.0,
            follow_redirects=True,
        )
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        logger.warning(
            "[%s] HTTP %d fetching history: %s",
            page_config.name,
            exc.response.status_code,
            exc.request.url,
        )
        return []
    except httpx.RequestError as exc:
        logger.warning("[%s] Network error fetching history: %s", page_config.name, exc)
        return []

    entries: list[FeedEntry] = parse_atom_feed(response.text)
    logger.debug(
        "[%s] History: %d feed entries fetched", page_config.name, len(entries)
    )

    results: list[IncidentUpdate] = []
    for entry in entries:
        update = feed_entry_to_update(entry, page_config.name, is_new=True)
        if page_config.api_base:
            update = await enrich_from_api(client, page_config, update)
        results.append(update)

    return results
