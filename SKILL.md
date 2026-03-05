---
name: roic-transcript
description: Fetch earnings call transcripts from roic.ai. Use when user asks for earnings call transcripts, conference call transcripts, or mentions roic.ai.
---

# roic-transcript v2

Fetch and parse earnings call transcripts from [roic.ai](https://www.roic.ai).

## When to Use

- User asks for an earnings call transcript
- User wants to list available transcripts for a ticker
- User mentions roic.ai transcripts

## Commands

### fetch — Get transcript(s)

```bash
# Single transcript
bash skills/roic-transcript/run.sh fetch -t SE -y 2025 -q 4
# Latest transcript (auto-detect)
bash skills/roic-transcript/run.sh fetch -t AFRM --latest
# Last N transcripts
bash skills/roic-transcript/run.sh fetch -t AAPL --last 3
# All quarters for a year
bash skills/roic-transcript/run.sh fetch -t SE -y 2025 --all-quarters
# Filter by speaker
bash skills/roic-transcript/run.sh fetch -t SE -y 2025 -q 4 --speaker "Forrest Li"
# Only Q&A section
bash skills/roic-transcript/run.sh fetch -t AAPL --latest --section qa
# Only prepared remarks
bash skills/roic-transcript/run.sh fetch -t AAPL --latest --section prepared
```

### list — List available transcripts

```bash
bash skills/roic-transcript/run.sh list -t SE [--json]
```

### search — Resolve company name to ticker

```bash
bash skills/roic-transcript/run.sh search "Affirm Holdings" [--json]
```

### self-test — Health check

```bash
bash skills/roic-transcript/run.sh self-test [--json]
```

## Parameters

| Param | Type | Description |
|-------|------|-------------|
| `--ticker` / `-t` | str | Stock ticker or company name |
| `--year` / `-y` | int | Fiscal year |
| `--quarter` / `-q` | int | Quarter 1-4 |
| `--latest` | flag | Auto-fetch most recent transcript |
| `--last N` | int | Fetch last N transcripts |
| `--all-quarters` | flag | Fetch all quarters for `--year` |
| `--speaker` | str+ | Filter by speaker name(s), partial match |
| `--section` | str | Filter: `prepared` or `qa` |
| `--json` | flag | Machine-readable JSON output |

## JSON Output

Each section includes `section_type: "prepared" | "qa"` for automatic separation of management remarks vs analyst Q&A.

```json
{
  "ok": true,
  "ticker": "SE", "year": 2025, "quarter": 4,
  "title": "Q4 2025 · Earnings Call Transcript",
  "date": "Mar 3, 2026",
  "sections": [
    {"speaker": "Forrest Li", "paragraphs": ["..."], "section_type": "prepared"}
  ],
  "section_count": 21,
  "full_text": "..."
}
```

## Features

- **Disk cache** — Transcripts cached 30 days (immutable content)
- **Company name resolution** — Accepts names, auto-resolves to ticker
- **Q&A boundary detection** — Auto-tags prepared remarks vs Q&A
- **Retry** — Transient errors (timeout, 5xx) auto-retry up to 2×
- **Batch** — `--last N` and `--all-quarters` for multi-transcript pulls

## Limitations

- Non-US stocks may require paid roic.ai subscription
- Relies on roic.ai HTML structure — may break on redesign
- Anonymous access only (no auth)
