# OpenAI Status Page Tracker

Automatically detects and logs incidents, outages, and degradations from the [OpenAI status page](https://status.openai.com/) — and any other status page that publishes an Atom feed.

## Example Output

**Live polling mode:**
```text
------------------------------------------------------------
[2026-02-23 16:09:30] Product: OpenAI - Conversations
Status: All impacted services have now fully recovered.
------------------------------------------------------------
```

**History mode (`--history`):**
```text
============================================================
Incident history for: OpenAI  [enriched]
============================================================

------------------------------------------------------------
[2026-02-23 16:09:30] Product: OpenAI - Conversations
Status: All impacted services have now fully recovered.
------------------------------------------------------------

------------------------------------------------------------
[2026-02-22 09:14:00] Product: OpenAI - Chat Completions
Status: We are investigating reports of degraded performance.
------------------------------------------------------------
```

---

## Installation & Running

This project supports both [uv](https://github.com/astral-sh/uv) (recommended) and standard Python tools.

### Option A: Using `uv` (Fastest)

`uv` handles the virtual environment and dependencies automatically — no manual setup required.

1. **Sync dependencies:**
   ```bash
   uv sync
   ```
2. **Run the tracker (live polling):**
   ```bash
   uv run main.py
   ```
3. **Print full incident history and exit:**
   ```bash
   uv run main.py --history
   ```

### Option B: Standard Python (pip)

1. **Create and activate a virtual environment (optional but recommended):**
   ```bash
   python -m venv .venv
   # Windows:
   .venv\Scripts\activate
   # Linux/macOS:
   source .venv/bin/activate
   ```
2. **Install dependencies:**
   ```bash
   pip install httpx
   ```
3. **Run the tracker (live polling):**
   ```bash
   python main.py
   ```
4. **Print full incident history and exit:**
   ```bash
   python main.py --history
   ```

---

## Detailed Command Line Usage

All flags work identically with `uv run main.py` and `python main.py`.

```bash
uv run main.py [FLAGS]
python main.py [FLAGS]
```

### Available Flags

| Flag | Description |
| :--- | :--- |
| `--history` | **History Mode.** Fetches the full enriched incident history from the feed, prints every incident to the console, then exits. Does not start the polling loop. Combine with `--no-enrich` for feed-only output. |
| `--interval <SECONDS>` | **Poll Interval.** How often the tracker checks for updates in live mode. Default is `60` seconds. Lower values detect incidents faster but increase network traffic. |
| `--verbose` | **Debug Logging.** Enables detailed diagnostic output to `stderr`. Shows connection attempts, ETag matches (304 responses), and parsing details. |
| `--no-enrich` | **Disable JSON API.** By default, the tracker calls the JSON API for each incident to get cleaner plain-text messages and authoritative status labels. This flag disables that, relying solely on the Atom feed. Works in both live and history modes. |

### Examples

**Print full enriched incident history and exit:**
```bash
uv run main.py --history
python main.py --history
```

**Print history using feed data only (no JSON API calls):**
```bash
uv run main.py --history --no-enrich
python main.py --history --no-enrich
```

**Print history with verbose debug output:**
```bash
uv run main.py --history --verbose
python main.py --history --verbose
```

**Live mode — detect incidents every 10 seconds with debug logs:**
```bash
uv run main.py --interval 10 --verbose
python main.py --interval 10 --verbose
```

**Live mode — low-traffic (no API enrichment, 5-minute interval):**
```bash
uv run main.py --interval 300 --no-enrich
python main.py --interval 300 --no-enrich
```

---

## How It Works

### Live Polling Mode (default)

The tracker polls the **Atom feed** (`https://status.openai.com/history.atom`) using HTTP conditional requests (`ETag` / `If-Modified-Since`).

1. **Efficiency:** If nothing has changed, the server responds with **HTTP 304 Not Modified**. No body is transferred, and no parsing happens.
2. **Detection:** If the feed has changed, the tracker diffs the entries against an in-memory "seen" set keyed by incident ID and last-updated timestamp.
3. **Enrichment:** For new/updated entries, it optionally calls the **JSON API** to get authoritative status labels and plain-text messages.
4. **Scaling:** All status pages run as concurrent `asyncio` tasks. You can track 100+ pages with minimal CPU and memory overhead — they share a single event loop and connection pool.

### History Mode (`--history`)

When `--history` is passed, the tracker:

1. Fetches the full Atom feed once (no conditional headers — all entries are returned).
2. Converts every entry to a structured `IncidentUpdate`.
3. Optionally enriches each entry via the JSON API (plain-text message, authoritative name/status) — skipped if `--no-enrich` is set.
4. Prints all incidents newest-first and exits. The polling loop is never started.

---

## Startup Behavior (Live Mode)

On the first poll in live mode, the tracker:
1. Fetches the current feed for all configured pages.
2. **Only prints active incidents** (status: Investigating, Identified, or Monitoring) to avoid flooding the console with resolved history.
3. Silently seeds all other incidents into memory so they are tracked going forward.
4. After the first poll, **all** subsequent changes — including resolutions — are printed in real-time.

> To see the full history of past incidents on demand, use `--history` instead.

---

## Adding More Status Pages

Edit the `PAGES` list in `main.py`. Any provider that publishes an Atom feed (incident.io, Atlassian Statuspage, Instatus, etc.) works out of the box:

```python
PAGES: list[PageConfig] = [
    PageConfig(
        name="OpenAI",
        feed_url="https://status.openai.com/history.atom",
        api_base="https://status.openai.com/proxy/status.openai.com",
    ),
    PageConfig(
        name="GitHub",
        feed_url="https://www.githubstatus.com/history.atom",
        # No api_base — feed-only enrichment
    ),
]
```

Set `api_base=None` (or omit it) for providers that don't expose a JSON API — the Atom feed parser handles those on its own.

---

## Project Structure

- `main.py`: Entry point, CLI argument parsing, page configuration, and history printing.
- `status_tracker/`: Core logic package.
    - `models.py`: Data classes (`PageConfig`, `FeedEntry`, `IncidentUpdate`).
    - `parser.py`: Atom XML parsing and HTML content extraction (status, message, affected components).
    - `client.py`: ETag-aware async HTTP client, JSON API enrichment, and `fetch_history()`.
    - `tracker.py`: Concurrent polling loops and change-detection logic.
