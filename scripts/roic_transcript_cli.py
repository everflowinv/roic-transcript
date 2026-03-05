#!/usr/bin/env python3
"""roic-transcript v2: Fetch earnings call transcripts from roic.ai.

Enhancements over v1:
  1. Company name → ticker auto-resolve via roic.ai search
  2. Disk cache (transcripts don't change)
  3. --speaker filter
  4. Prepared remarks vs Q&A section tagging
  5. --latest flag (auto-detect most recent transcript)
  6. Multi-quarter batch (--all-quarters, --last N)
"""

import argparse
import hashlib
import importlib
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

VERSION = "roic-transcript-v2"
BASE_URL = "https://www.roic.ai/quote"
CACHE_DIR = Path(__file__).resolve().parent / ".cache"
CACHE_MAX_AGE_S = 86400 * 30  # 30 days — transcripts are immutable

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

# ── Helpers ──────────────────────────────────────────────────────────────

def emit_json(payload):
    print(json.dumps(payload, ensure_ascii=False, default=str))


def error_hint(err: Exception) -> str:
    msg = str(err).lower()
    if "ssl" in msg or "tls" in msg:
        return "TLS/SSL failure. Check proxy/network settings."
    if "404" in msg or "not found" in msg:
        return "Transcript not found. Verify ticker, year, and quarter."
    if "403" in msg or "forbidden" in msg:
        return "Access denied. Non-US stocks may require a paid roic.ai subscription."
    if "timeout" in msg:
        return "Request timed out. Check network or retry."
    if "upgrade" in msg or "premium" in msg:
        return "This transcript requires a roic.ai premium subscription."
    if "no ticker" in msg or "resolve" in msg:
        return "Could not resolve company name to ticker. Try the exact ticker symbol."
    return "Check arguments and environment, then retry."


def print_error(prefix: str, err: Exception, as_json: bool = False):
    payload = {
        "ok": False, "error": str(err), "hint": error_hint(err),
        "meta": {"version": VERSION, "ts": datetime.now().isoformat(timespec="seconds")},
    }
    if as_json:
        emit_json(payload)
    else:
        print(f"{prefix}: {payload['error']}", file=sys.stderr)
        print(f"Hint: {payload['hint']}", file=sys.stderr)


def _log(msg: str, args=None):
    if args and getattr(args, "quiet", False):
        return
    print(msg, file=sys.stderr)


def _retry_call(fn, max_retries=2, backoff=2.0):
    last_err = None
    for attempt in range(max_retries + 1):
        try:
            return fn()
        except Exception as e:
            last_err = e
            msg = str(e).lower()
            transient = any(k in msg for k in ["timeout", "timed out", "502", "503", "429"])
            if not transient or attempt == max_retries:
                raise
            time.sleep(backoff * (attempt + 1))
    raise last_err


# ── Cache ────────────────────────────────────────────────────────────────

def _cache_key(*args):
    raw = "|".join(str(a) for a in args)
    return hashlib.md5(raw.encode()).hexdigest()[:16]


def _cache_get(key):
    path = CACHE_DIR / f"{key}.json"
    if path.exists():
        age = time.time() - path.stat().st_mtime
        if age < CACHE_MAX_AGE_S:
            try:
                return json.loads(path.read_text())
            except Exception:
                pass
    return None


def _cache_set(key, data):
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    try:
        (CACHE_DIR / f"{key}.json").write_text(json.dumps(data, ensure_ascii=False, default=str))
    except Exception:
        pass


# ── Company Name → Ticker Resolution ────────────────────────────────────

def resolve_ticker(query: str) -> str:
    """Resolve a company name or ticker to its roic.ai ticker.
    If query looks like a ticker already (all caps, 1-5 chars), return as-is.
    Otherwise, search roic.ai.
    """
    q = query.strip()
    # Already a ticker?
    if re.match(r"^[A-Z]{1,5}$", q):
        return q

    import httpx

    # Try roic.ai search API
    ck = _cache_key("resolve", q.lower())
    cached = _cache_get(ck)
    if cached:
        return cached.get("ticker", q.upper())

    try:
        search_url = "https://www.roic.ai/api/search"
        def do_search():
            with httpx.Client(timeout=15, follow_redirects=True, headers=HEADERS) as client:
                resp = client.get(search_url, params={"q": q})
                resp.raise_for_status()
                return resp.json()

        data = _retry_call(do_search)
        # Expect a list of results with ticker/symbol fields
        if isinstance(data, list) and data:
            ticker = data[0].get("ticker") or data[0].get("symbol") or data[0].get("id", "")
            if ticker:
                _cache_set(ck, {"ticker": ticker.upper(), "query": q})
                return ticker.upper()
    except Exception:
        pass

    # Fallback: try fetching /quote/<QUERY>/transcripts and see if it redirects
    try:
        candidate = q.upper().replace(" ", "")[:5]
        with httpx.Client(timeout=15, follow_redirects=True, headers=HEADERS) as client:
            resp = client.get(f"{BASE_URL}/{candidate}/transcripts")
            if resp.status_code == 200:
                return candidate
    except Exception:
        pass

    raise ValueError(f"Could not resolve '{query}' to a ticker. Try using the exact ticker symbol.")


# ── List Available Transcripts ───────────────────────────────────────────

def list_transcripts(ticker: str) -> list[dict]:
    """Return list of available transcripts for a ticker."""
    import httpx
    from bs4 import BeautifulSoup

    ck = _cache_key("list", ticker.upper())
    cached = _cache_get(ck)
    if cached:
        return cached

    url = f"{BASE_URL}/{ticker.upper()}/transcripts"

    def do_fetch():
        with httpx.Client(timeout=30, follow_redirects=True, headers=HEADERS) as client:
            resp = client.get(url)
            resp.raise_for_status()
            return resp.text

    html = _retry_call(do_fetch)
    soup = BeautifulSoup(html, "lxml")

    transcripts = []
    nav = soup.find("nav", class_=lambda c: c and "scrollbar-custom" in c)
    search_root = nav if nav else soup
    for h3 in search_root.find_all("h3"):
        year_text = h3.get_text(strip=True)
        if not year_text.isdigit():
            continue
        year = int(year_text)
        ul = h3.find_next("ul")
        if not ul:
            continue
        for li in ul.find_all("li"):
            link = li.find("a")
            if not link:
                continue
            href = link.get("href", "")
            ps = li.find_all("p")
            quarter_text = ps[0].get_text(strip=True) if ps else ""
            date_text = ps[1].get_text(strip=True) if len(ps) > 1 else ""
            q_match = re.search(r"(\d)", quarter_text)
            quarter = int(q_match.group(1)) if q_match else 0
            transcripts.append({
                "year": year, "quarter": quarter,
                "quarter_label": quarter_text, "date": date_text,
                "url": f"https://www.roic.ai{href}" if href.startswith("/") else href,
            })

    # Cache list for 24h (new transcripts can appear)
    _cache_set(ck, transcripts)
    return transcripts


# ── Q&A Boundary Detection ───────────────────────────────────────────────

_QA_TRIGGERS = re.compile(
    r"(open the call to questions|open.*for questions|ready to open.*questions|"
    r"begin.*question.*answer|Q\s*&\s*A session|question-and-answer|"
    r"open.*line.*for questions|begin the Q&A|start.*Q&A)",
    re.IGNORECASE,
)


def _tag_sections(sections: list[dict]) -> list[dict]:
    """Add 'section_type' = 'prepared' | 'qa' to each section.

    Heuristic: the Q&A transition is a SHORT section (typically from Operator or IR)
    that mentions opening for questions. Long prepared-remarks sections that mention
    "open the call to questions" as a forward-looking statement are NOT the boundary.
    We require: total text < 500 chars AND the trigger pattern matches.
    If no clear boundary is found, look for the first Operator section after index 2
    that contains "[Operator Instructions]" or a question line-up.
    """
    qa_idx = None

    for i, s in enumerate(sections):
        if i < 2:
            continue  # skip first 2 sections (always prepared)
        all_text = " ".join(s["paragraphs"])
        # Short transitional section with Q&A trigger
        if len(all_text) < 500 and _QA_TRIGGERS.search(all_text):
            qa_idx = i
            break

    # Fallback: find Operator with "[Operator Instructions]" after first few sections
    if qa_idx is None:
        for i, s in enumerate(sections):
            if i < 2:
                continue
            if s["speaker"].lower() == "operator":
                all_text = " ".join(s["paragraphs"])
                if re.search(r"\[Operator Instructions\]|first question|Your first question", all_text, re.IGNORECASE):
                    qa_idx = i
                    break

    for i, s in enumerate(sections):
        s["section_type"] = "qa" if (qa_idx is not None and i >= qa_idx) else "prepared"

    return sections


# ── Core Fetch ───────────────────────────────────────────────────────────

def fetch_transcript(ticker: str, year: int, quarter: int, verbose: bool = False,
                     use_cache: bool = True) -> dict:
    """Fetch and parse a transcript from roic.ai. Returns structured dict."""
    import httpx
    from bs4 import BeautifulSoup

    ticker = ticker.upper()

    # Check cache
    if use_cache:
        ck = _cache_key("transcript", ticker, year, quarter)
        cached = _cache_get(ck)
        if cached:
            if verbose:
                _log(f"[cache hit] {ticker} Q{quarter} {year}")
            return cached

    url = f"{BASE_URL}/{ticker}/transcripts/{year}-year/{quarter}-quarter"

    def do_fetch():
        with httpx.Client(timeout=30, follow_redirects=True, headers=HEADERS) as client:
            resp = client.get(url)
            resp.raise_for_status()
            return resp.text

    html = _retry_call(do_fetch)
    soup = BeautifulSoup(html, "lxml")

    upgrade_el = soup.find("strong", string=re.compile(r"Upgrade to Unlock", re.I))

    # ── Title & date ──
    title, date_str = "", ""
    for h2 in soup.find_all("h2"):
        txt = h2.get_text(strip=True)
        if "·" in txt and "Earnings Call Transcript" in txt:
            title = txt
            parent = h2.parent
            if parent:
                p = parent.find("p")
                if p:
                    date_str = p.get_text(strip=True)
            break
    if not title:
        for h2 in soup.find_all("h2"):
            txt = h2.get_text(strip=True)
            if "Earnings Call Transcript" in txt and "Transcripts" not in txt:
                title = txt
                break

    # ── Parse speaker blocks ──
    sections = []
    col3 = soup.find("div", class_=lambda c: c and "lg:col-span-3" in c)
    content_div = col3.find("div", class_=lambda c: c and "space-y-10" in c) if col3 else None

    if content_div:
        for block in (c for c in content_div.children if hasattr(c, "name") and c.name):
            w1112 = block.find("div", class_=lambda c: c and "w-11/12" in c)
            if not w1112:
                continue
            inner_divs = [c for c in w1112.children if hasattr(c, "name") and c.name]
            text_div = None
            for d in reversed(inner_divs):
                if len(d.get_text(strip=True)) > 2:
                    text_div = d
                    break
            if not text_div:
                continue
            ps = text_div.find_all("p")
            if not ps:
                continue
            speaker = ps[0].get_text(strip=True)
            paragraphs = [p.get_text(strip=True) for p in ps[1:] if p.get_text(strip=True)]
            sections.append({"speaker": speaker, "paragraphs": paragraphs})

    if not sections:
        msg = f"No transcript content found for {ticker} Q{quarter} {year}."
        if upgrade_el:
            msg += " This may be a non-US stock requiring a premium subscription."
        else:
            msg += " The page may have changed structure or the transcript doesn't exist."
        raise ValueError(msg)

    # Tag prepared vs Q&A
    _tag_sections(sections)

    # Build full_text
    full_text_parts = []
    for s in sections:
        full_text_parts.append(f"\n## {s['speaker']}\n")
        for p in s["paragraphs"]:
            full_text_parts.append(p)
    full_text = "\n\n".join(full_text_parts)

    result = {
        "ticker": ticker, "year": year, "quarter": quarter,
        "title": title, "date": date_str, "url": url,
        "sections": sections, "section_count": len(sections),
        "full_text": full_text,
    }

    # Cache it
    if use_cache:
        ck = _cache_key("transcript", ticker, year, quarter)
        _cache_set(ck, result)

    return result


# ── Section Filtering Helpers ────────────────────────────────────────────

def filter_by_speaker(result: dict, speakers: list[str]) -> dict:
    """Filter sections to only include specified speakers (case-insensitive partial match)."""
    speakers_lower = [s.lower() for s in speakers]
    filtered = [s for s in result["sections"]
                if any(sp in s["speaker"].lower() for sp in speakers_lower)]
    result = dict(result)
    result["sections"] = filtered
    result["section_count"] = len(filtered)
    # Rebuild full_text
    parts = []
    for s in filtered:
        parts.append(f"\n## {s['speaker']}\n")
        parts.extend(s["paragraphs"])
    result["full_text"] = "\n\n".join(parts)
    return result


def filter_by_section_type(result: dict, section_type: str) -> dict:
    """Filter to only 'prepared' or 'qa' sections."""
    filtered = [s for s in result["sections"] if s.get("section_type") == section_type]
    result = dict(result)
    result["sections"] = filtered
    result["section_count"] = len(filtered)
    parts = []
    for s in filtered:
        parts.append(f"\n## {s['speaker']}\n")
        parts.extend(s["paragraphs"])
    result["full_text"] = "\n\n".join(parts)
    return result


# ── Commands ─────────────────────────────────────────────────────────────

def _apply_filters(result: dict, args) -> dict:
    """Apply --speaker and --section filters."""
    if getattr(args, "speaker", None):
        result = filter_by_speaker(result, args.speaker)
    if getattr(args, "section", None):
        result = filter_by_section_type(result, args.section)
    return result


def _print_result(result: dict, args):
    if getattr(args, "json", False):
        emit_json({"ok": True, **result})
    else:
        print(f"# {result['title']}")
        if result["date"]:
            print(f"Date: {result['date']}")
        print(f"URL: {result['url']}")
        print(f"Sections: {result['section_count']}")
        print("=" * 60)
        print(result["full_text"])


def cmd_fetch(args):
    """Fetch a transcript (supports --latest, --last N, --all-quarters)."""
    ticker = resolve_ticker(args.ticker)

    # ── --latest mode ──
    if getattr(args, "latest", False):
        _log(f"Finding latest transcript for {ticker}...", args)
        available = list_transcripts(ticker)
        if not available:
            raise ValueError(f"No transcripts found for {ticker}.")
        latest = available[0]  # already sorted newest-first
        args.year = latest["year"]
        args.quarter = latest["quarter"]
        _log(f"Latest: Q{args.quarter} {args.year} ({latest['date']})", args)

    # ── --all-quarters mode ──
    if getattr(args, "all_quarters", False):
        _log(f"Fetching all quarters for {ticker} {args.year}...", args)
        available = list_transcripts(ticker)
        quarters = [t for t in available if t["year"] == args.year]
        if not quarters:
            raise ValueError(f"No transcripts for {ticker} in {args.year}.")
        all_results = []
        for t in quarters:
            _log(f"  Fetching Q{t['quarter']} {t['year']}...", args)
            r = fetch_transcript(ticker, t["year"], t["quarter"], verbose=getattr(args, "verbose", False))
            r = _apply_filters(r, args)
            all_results.append(r)
        if getattr(args, "json", False):
            emit_json({"ok": True, "ticker": ticker, "year": args.year, "count": len(all_results), "transcripts": all_results})
        else:
            for r in all_results:
                _print_result(r, args)
                print("\n")
        return

    # ── --last N mode ──
    last_n = getattr(args, "last", None)
    if last_n:
        _log(f"Fetching last {last_n} transcripts for {ticker}...", args)
        available = list_transcripts(ticker)
        if not available:
            raise ValueError(f"No transcripts found for {ticker}.")
        targets = available[:last_n]
        all_results = []
        for t in targets:
            _log(f"  Fetching Q{t['quarter']} {t['year']}...", args)
            r = fetch_transcript(ticker, t["year"], t["quarter"], verbose=getattr(args, "verbose", False))
            r = _apply_filters(r, args)
            all_results.append(r)
        if getattr(args, "json", False):
            emit_json({"ok": True, "ticker": ticker, "count": len(all_results), "transcripts": all_results})
        else:
            for r in all_results:
                _print_result(r, args)
                print("\n")
        return

    # ── Single fetch ──
    if not getattr(args, "year", None) or not getattr(args, "quarter", None):
        raise ValueError("Specify --year and --quarter, or use --latest / --last N.")

    _log(f"Fetching {ticker} Q{args.quarter} {args.year} from roic.ai...", args)
    result = fetch_transcript(ticker, args.year, args.quarter, verbose=getattr(args, "verbose", False))
    result = _apply_filters(result, args)
    _print_result(result, args)


def cmd_list(args):
    """List available transcripts for a ticker."""
    ticker = resolve_ticker(args.ticker)
    _log(f"Listing transcripts for {ticker}...", args)
    transcripts = list_transcripts(ticker)

    if getattr(args, "json", False):
        emit_json({"ok": True, "ticker": ticker, "transcripts": transcripts, "count": len(transcripts)})
    else:
        print(f"Transcripts for {ticker} ({len(transcripts)} found):")
        print("-" * 50)
        current_year = None
        for t in transcripts:
            if t["year"] != current_year:
                current_year = t["year"]
                print(f"\n  {current_year}:")
            print(f"    Q{t['quarter']}  {t['date']:>8}  {t['url']}")


def cmd_search(args):
    """Search/resolve a company name to ticker."""
    ticker = resolve_ticker(args.query)
    if getattr(args, "json", False):
        emit_json({"ok": True, "query": args.query, "ticker": ticker})
    else:
        print(f"{args.query} → {ticker}")


def cmd_self_test(args):
    """Run health checks."""
    checks = []

    def run_check(name, fn):
        try:
            fn()
            checks.append({"name": name, "ok": True})
        except Exception as e:
            checks.append({"name": name, "ok": False, "error": str(e), "hint": error_hint(e)})

    run_check("python-runtime", lambda: None)
    run_check("import.httpx", lambda: importlib.import_module("httpx"))
    run_check("import.bs4", lambda: importlib.import_module("bs4"))
    run_check("import.lxml", lambda: importlib.import_module("lxml"))

    def live_test():
        result = fetch_transcript("AAPL", 2024, 4, use_cache=False)
        assert result["sections"], "No sections parsed"
        assert len(result["sections"]) > 3, f"Only {len(result['sections'])} sections"
        assert result["title"], "No title found"
        # Verify Q&A tagging
        types = set(s.get("section_type") for s in result["sections"])
        assert "prepared" in types, "No prepared sections tagged"
        assert "qa" in types, "No Q&A sections tagged"

    run_check("live-fetch-AAPL-Q4-2024", live_test)

    ok = all(c.get("ok") for c in checks)
    payload = {
        "ok": ok, "checks": checks,
        "meta": {"version": VERSION, "ts": datetime.now().isoformat(timespec="seconds")},
    }
    if getattr(args, "json", False):
        emit_json(payload)
    else:
        _log(f"Self-test: {'PASS' if ok else 'FAIL'}", args)
        for c in checks:
            status = "PASS" if c["ok"] else "FAIL"
            print(f"  [{status}] {c['name']}")
            if not c["ok"]:
                print(f"         error: {c.get('error', '')}")
                print(f"         hint: {c.get('hint', '')}")


# ── Main ─────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Fetch earnings call transcripts from roic.ai (v2)")
    parser.add_argument("--version", action="version", version=VERSION)

    subparsers = parser.add_subparsers(dest="command", required=True)

    def add_common(p):
        p.add_argument("--json", action="store_true", help="JSON output")
        p.add_argument("--verbose", action="store_true", help="Verbose logs")
        p.add_argument("--quiet", action="store_true", help="Suppress logs")

    def add_filters(p):
        p.add_argument("--speaker", nargs="+", help="Filter by speaker name(s), partial match")
        p.add_argument("--section", choices=["prepared", "qa"], help="Filter by section type")

    # fetch
    p = subparsers.add_parser("fetch", help="Fetch transcript(s)")
    p.add_argument("--ticker", "-t", required=True, help="Stock ticker or company name")
    p.add_argument("--year", "-y", type=int, help="Fiscal year")
    p.add_argument("--quarter", "-q", type=int, choices=[1, 2, 3, 4], help="Quarter (1-4)")
    p.add_argument("--latest", action="store_true", help="Auto-fetch the most recent transcript")
    p.add_argument("--last", type=int, metavar="N", help="Fetch last N transcripts")
    p.add_argument("--all-quarters", action="store_true", help="Fetch all quarters for --year")
    add_filters(p)
    add_common(p)
    p.set_defaults(func=cmd_fetch)

    # list
    p = subparsers.add_parser("list", help="List available transcripts")
    p.add_argument("--ticker", "-t", required=True, help="Stock ticker or company name")
    add_common(p)
    p.set_defaults(func=cmd_list)

    # search (name → ticker)
    p = subparsers.add_parser("search", help="Resolve company name to ticker")
    p.add_argument("query", help="Company name or ticker")
    add_common(p)
    p.set_defaults(func=cmd_search)

    # self-test
    p = subparsers.add_parser("self-test", help="Health checks")
    add_common(p)
    p.set_defaults(func=cmd_self_test)

    args = parser.parse_args()
    try:
        args.func(args)
    except Exception as e:
        print_error("Error", e, as_json=getattr(args, "json", False))
        sys.exit(1)


if __name__ == "__main__":
    main()
