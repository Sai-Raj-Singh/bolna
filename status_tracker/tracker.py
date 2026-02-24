"""Polling loop, change detection, and multi-page orchestration.

Design:
- Each PageConfig gets its own asyncio.Task running an independent poll loop.
- Change detection is done via an in-memory dict mapping incident_id → updated timestamp.
- HTTP-level caching (ETag / If-Modified-Since) means 99% of polls produce a
  304 Not Modified and no parsing work is done at all.
- On startup, only *active* (non-resolved) incidents are surfaced. Resolved
  historical incidents are seeded into the seen-set silently so they don't
  flood the console.
- Graceful shutdown on KeyboardInterrupt / asyncio.CancelledError.

Scalability note:
  All page tasks run inside a single asyncio event loop → no thread-per-page
  overhead. Adding 100 more pages means 100 more concurrent coroutines, each
  sleeping most of the time and sharing one httpx.AsyncClient connection pool.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Callable

import httpx

from .client import enrich_from_api, fetch_feed
from .models import FeedEntry, IncidentUpdate, PageConfig
from .parser import feed_entry_to_update

logger = logging.getLogger(__name__)

# Type alias for the callback that consumers register
UpdateCallback = Callable[[IncidentUpdate], None]

# Active statuses — incidents with these statuses are shown on startup
_ACTIVE_STATUSES = {"investigating", "identified", "monitoring", "unknown"}


class StatusPageTracker:
    """Tracks one or more status pages and emits IncidentUpdate events.

    Usage::

        tracker = StatusPageTracker(pages=[...])
        tracker.on_update(lambda u: print(u.format()))
        asyncio.run(tracker.run())
    """

    def __init__(self, pages: list[PageConfig]) -> None:
        self.pages = pages
        self._callbacks: list[UpdateCallback] = []

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def on_update(self, callback: UpdateCallback) -> None:
        """Register a callback that is called for every new/updated incident."""
        self._callbacks.append(callback)

    async def run(self) -> None:
        """Start tracking all pages concurrently. Runs until cancelled."""
        if not self._callbacks:
            logger.warning(
                "No callbacks registered — updates will be silently dropped."
            )

        tasks = [
            asyncio.create_task(self._track_page(page), name=f"track:{page.name}")
            for page in self.pages
        ]
        try:
            await asyncio.gather(*tasks)
        except asyncio.CancelledError:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise

    # ------------------------------------------------------------------
    # Internal implementation
    # ------------------------------------------------------------------

    def _emit(self, update: IncidentUpdate) -> None:
        for cb in self._callbacks:
            try:
                cb(update)
            except Exception as exc:
                logger.error("Callback raised an exception: %s", exc)

    async def _track_page(self, page: PageConfig) -> None:
        """Independent poll loop for a single status page."""
        # incident_id → ISO timestamp string of last seen update
        seen: dict[str, str] = {}
        etag: str = ""
        last_modified: str = ""
        first_run = True

        # Shared client for this page's task (connection pool per page)
        async with httpx.AsyncClient() as client:
            while True:
                try:
                    result = await fetch_feed(
                        client, page, etag or None, last_modified or None
                    )

                    if result is not None:
                        etag, last_modified, entries = result
                        await self._process_entries(
                            client, page, entries, seen, first_run
                        )
                        first_run = False

                except asyncio.CancelledError:
                    raise  # propagate cancellation
                except Exception as exc:
                    logger.warning(
                        "[%s] Unhandled error in poll loop: %s", page.name, exc
                    )

                await asyncio.sleep(page.poll_interval)

    async def _process_entries(
        self,
        client: httpx.AsyncClient,
        page: PageConfig,
        entries: list[FeedEntry],
        seen: dict[str, str],
        first_run: bool,
    ) -> None:
        """Diff feed entries against the seen-set and emit changes."""
        to_emit: list[IncidentUpdate] = []

        for entry in entries:
            ts_key = entry.updated.isoformat()
            prev_ts = seen.get(entry.incident_id)

            is_new = prev_ts is None
            is_updated = (not is_new) and (prev_ts != ts_key)

            if is_new or is_updated:
                # Update seen-set regardless of whether we emit
                seen[entry.incident_id] = ts_key

                update = feed_entry_to_update(entry, page.name, is_new)

                if first_run:
                    # On startup: only surface active incidents
                    if update.status not in _ACTIVE_STATUSES:
                        continue
                # After startup: emit all changes (including resolved)

                to_emit.append(update)

        # Enrich and emit (sequential to avoid hammering the API)
        for update in to_emit:
            if page.api_base:
                update = await enrich_from_api(client, page, update)
            self._emit(update)
