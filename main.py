"""OpenAI Status Page Tracker — entry point.

Usage:
    python main.py                    # default: 60s poll interval
    python main.py --interval 30      # custom poll interval (seconds)
    python main.py --verbose          # enable debug logging
    python main.py --no-enrich        # skip JSON API enrichment

The tracker uses an event-driven Atom feed polling approach with HTTP
conditional requests (ETag / If-Modified-Since).  When the feed has not
changed the server returns HTTP 304 Not Modified with no body, so bandwidth
usage is near-zero between incidents.

Adding more status pages is a one-line change in the PAGES list — the
architecture scales to 100+ pages because all poll loops run as concurrent
asyncio tasks inside a single event loop (no threads required).

Example output:
    ------------------------------------------------------------
    [2025-11-03 14:32:00] Product: OpenAI - Chat Completions
    Status: Degraded performance due to upstream issue
    ------------------------------------------------------------
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from status_tracker.models import IncidentUpdate, PageConfig
from status_tracker.tracker import StatusPageTracker

# ---------------------------------------------------------------------------
# Status page configuration
# ---------------------------------------------------------------------------
# Add entries here to track additional providers. Any status page that
# publishes an Atom feed works out of the box.  Set api_base=None if there
# is no JSON API to enrich from.
PAGES: list[PageConfig] = [
    PageConfig(
        name="OpenAI",
        feed_url="https://status.openai.com/history.atom",
        api_base="https://status.openai.com/proxy/status.openai.com",
        poll_interval=60,  # overridden by --interval flag
    ),
    # Examples of additional providers (uncomment to enable):
    # PageConfig(
    #     name="GitHub",
    #     feed_url="https://www.githubstatus.com/history.atom",
    # ),
    # PageConfig(
    #     name="Stripe",
    #     feed_url="https://status.stripe.com/history.atom",
    # ),
    # PageConfig(
    #     name="Anthropic",
    #     feed_url="https://status.anthropic.com/history.atom",
    # ),
]

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

SEPARATOR = "-" * 60


def setup_logging(verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.WARNING
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        stream=sys.stderr,
    )


def on_update(update: IncidentUpdate) -> None:
    """Console callback: print a formatted incident event."""
    print(SEPARATOR)
    print(update.format())
    print(SEPARATOR)
    print(flush=True)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="status-tracker",
        description="Track OpenAI (and other) status page incidents in real time.",
    )
    parser.add_argument(
        "--interval",
        type=int,
        default=60,
        metavar="SECONDS",
        help="Poll interval in seconds (default: 60). Lower values mean faster detection.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable debug logging to stderr.",
    )
    parser.add_argument(
        "--no-enrich",
        action="store_true",
        dest="no_enrich",
        help="Disable JSON API enrichment (uses Atom feed only — fewer HTTP requests).",
    )
    return parser.parse_args()


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


async def main() -> None:
    args = parse_args()
    setup_logging(args.verbose)

    # Apply CLI overrides to page configs
    pages = [
        PageConfig(
            name=p.name,
            feed_url=p.feed_url,
            api_base=None if args.no_enrich else p.api_base,
            poll_interval=args.interval,
        )
        for p in PAGES
    ]

    enrich_label = "off" if args.no_enrich else "on (JSON API)"
    print("OpenAI Status Page Tracker")
    print(f"Tracking {len(pages)} page(s): {', '.join(p.name for p in pages)}")
    print(f"Poll interval: {args.interval}s  |  Enrichment: {enrich_label}")
    print("Press Ctrl+C to stop.\n")
    print("=" * 60)

    tracker = StatusPageTracker(pages=pages)
    tracker.on_update(on_update)

    try:
        await tracker.run()
    except (KeyboardInterrupt, asyncio.CancelledError):
        print("\nShutting down. Goodbye.")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
