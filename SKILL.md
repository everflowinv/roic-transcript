---
name: roic-transcript
description: Fetch earnings call transcripts from roic.ai. Use when user asks for earnings call transcripts, conference call transcripts, or mentions roic.ai.
---

# roic-transcript

Fetch and parse earnings call transcripts from [roic.ai](https://www.roic.ai).

## When to Use

- User asks for an earnings call transcript for a specific company + quarter
- User wants to list available transcripts for a ticker
- User mentions roic.ai transcripts

## Commands

### fetch — Get a specific transcript

```bash
bash skills/roic-transcript/run.sh fetch --ticker <TICKER> --year <YEAR> --quarter <1-4> [--json]
```

**Example:**
```bash
bash skills/roic-transcript/run.sh fetch -t SE -y 2025 -q 4
bash skills/roic-transcript/run.sh fetch -t AAPL -y 2024 -q 4 --json
```

**JSON output structure:**
```json
{
  "ok": true,
  "ticker": "SE",
  "year": 2025,
  "quarter": 4,
  "title": "Q4 2025 · Earnings Call Transcript",
  "date": "Mar 3, 2026",
  "url": "https://www.roic.ai/quote/SE/transcripts/2025-year/4-quarter",
  "sections": [
    {"speaker": "Operator", "paragraphs": ["..."]},
    {"speaker": "Forrest Li", "paragraphs": ["...", "..."]}
  ],
  "section_count": 21,
  "full_text": "## Operator\n\n..."
}
```

### list — List available transcripts

```bash
bash skills/roic-transcript/run.sh list --ticker <TICKER> [--json]
```

### self-test — Health check

```bash
bash skills/roic-transcript/run.sh self-test [--json]
```

## Parameters

| Param | Type | Required | Description |
|-------|------|----------|-------------|
| `--ticker` / `-t` | str | Yes | Stock ticker (e.g. AAPL, SE, MSFT) |
| `--year` / `-y` | int | Yes (fetch) | Fiscal year |
| `--quarter` / `-q` | int | Yes (fetch) | Quarter 1-4 |
| `--json` | flag | No | Machine-readable JSON output |
| `--verbose` | flag | No | Verbose logging |
| `--quiet` | flag | No | Suppress non-error logs |

## Limitations

- **Non-US stocks** may require a paid roic.ai subscription (returns error with hint)
- Relies on roic.ai's HTML structure — may break if they redesign
- No authentication support yet (uses anonymous access)

## Dependencies

- `httpx` — HTTP client
- `beautifulsoup4` + `lxml` — HTML parsing

Auto-bootstrapped via `run.sh` (venv + pip install on first run).
