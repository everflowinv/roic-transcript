#!/usr/bin/env python3
"""roic-transcript: Fetch earnings call transcripts from roic.ai."""

import argparse
import importlib
import json
import os
import re
import sys
import time
from datetime import datetime

TEMPLATE_VERSION = "roic-transcript-v1"
BASE_URL = "https://www.roic.ai/quote"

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
    return "Check arguments and environment, then retry."


def print_error(prefix: str, err: Exception, as_json: bool = False):
    payload = {
        "ok": False,
        "error": str(err),
        "hint": error_hint(err),
        "meta": {"version": TEMPLATE_VERSION, "ts": datetime.now().isoformat(timespec="seconds")},
    }
    if as_json:
        emit_json(payload)
    else:
        print(f"{prefix}: {payload['error']}", file=sys.stderr)
        print(f"Hint: {payload['hint']}", file=sys.stderr)


def _log(msg: str, args):
    if not getattr(args, "quiet", False):
        print(msg, file=sys.stderr)


def _retry_call(fn, max_retries=2, backoff=2.0):
    """Retry on transient errors (timeout, 5xx)."""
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
    raise last_err  # unreachable but satisfies linter


# ── Core Logic ───────────────────────────────────────────────────────────

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


def build_url(ticker: str, year: int, quarter: int) -> str:
    """Build roic.ai transcript URL."""
    return f"{BASE_URL}/{ticker.upper()}/transcripts/{year}-year/{quarter}-quarter"


def fetch_transcript(ticker: str, year: int, quarter: int, verbose: bool = False) -> dict:
    """Fetch and parse a transcript from roic.ai.

    Returns:
        {
            "ticker": str,
            "year": int,
            "quarter": int,
            "title": str,         # e.g. "Q4 2025 · Earnings Call Transcript"
            "date": str,          # e.g. "Mar 3, 2026"
            "url": str,
            "sections": [
                {"speaker": str, "paragraphs": [str, ...]}
            ],
            "full_text": str      # plain-text concatenation
        }
    """
    import httpx
    from bs4 import BeautifulSoup

    url = build_url(ticker, year, quarter)

    def do_fetch():
        with httpx.Client(timeout=30, follow_redirects=True, headers=HEADERS) as client:
            resp = client.get(url)
            resp.raise_for_status()
            return resp.text

    html = _retry_call(do_fetch)
    soup = BeautifulSoup(html, "lxml")

    # ── Check for paywall / upgrade notice ──
    upgrade_el = soup.find("strong", string=re.compile(r"Upgrade to Unlock", re.I))
    # Even with the upgrade notice, US stocks still render content below it.
    # We only fail if there's NO transcript content at all.

    # ── Extract title and date ──
    title = ""
    date_str = ""
    # Title h2 contains "·" like "Q4 2025 · Earnings Call Transcript"
    # (There's also a directory h2 "Earnings Call Transcripts" we want to skip)
    h2s = soup.find_all("h2")
    for h2 in h2s:
        txt = h2.get_text(strip=True)
        if "·" in txt and "Earnings Call Transcript" in txt:
            title = txt
            # Date is in a sibling <p> inside the same parent
            parent = h2.parent
            if parent:
                p = parent.find("p")
                if p:
                    date_str = p.get_text(strip=True)
            break
    if not title:
        # Fallback: any h2 with "Earnings Call Transcript" (singular)
        for h2 in h2s:
            txt = h2.get_text(strip=True)
            if "Earnings Call Transcript" in txt and "Transcripts" not in txt:
                title = txt
                break

    # ── Parse transcript blocks ──
    # Structure: lg:col-span-3 > rounded-lg > [header, space-y-10]
    # space-y-10 contains N speaker blocks, each:
    #   flex justify-start > flex w-11/12 > [avatar, spacer, content_div(relative max-w-xl)]
    #   content_div: p[0]=speaker name, p[1:]=paragraphs

    sections = []

    col3 = soup.find("div", class_=lambda c: c and "lg:col-span-3" in c)
    content_div = None
    if col3:
        content_div = col3.find("div", class_=lambda c: c and "space-y-10" in c)

    if content_div:
        blocks = [c for c in content_div.children if hasattr(c, "name") and c.name]
        for block in blocks:
            # Find the content wrapper (relative max-w-xl or similar)
            w1112 = block.find("div", class_=lambda c: c and "w-11/12" in c)
            if not w1112:
                continue
            # The content div is the last child with actual text (skip avatar divs)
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
            paragraphs = []
            for p in ps[1:]:
                txt = p.get_text(strip=True)
                if txt:
                    paragraphs.append(txt)

            sections.append({"speaker": speaker, "paragraphs": paragraphs})

    if not sections:
        if upgrade_el:
            raise ValueError(
                f"No transcript content found for {ticker} Q{quarter} {year}. "
                "This may be a non-US stock requiring a premium subscription."
            )
        raise ValueError(
            f"No transcript content found for {ticker} Q{quarter} {year}. "
            "The page may have changed structure or the transcript doesn't exist."
        )

    # Build full_text
    full_text_parts = []
    for s in sections:
        full_text_parts.append(f"\n## {s['speaker']}\n")
        for p in s["paragraphs"]:
            full_text_parts.append(p)
    full_text = "\n\n".join(full_text_parts)

    return {
        "ticker": ticker.upper(),
        "year": year,
        "quarter": quarter,
        "title": title,
        "date": date_str,
        "url": url,
        "sections": sections,
        "section_count": len(sections),
        "full_text": full_text,
    }


# ── Commands ─────────────────────────────────────────────────────────────

def cmd_fetch(args):
    """Fetch a transcript."""
    _log(f"Fetching {args.ticker} Q{args.quarter} {args.year} from roic.ai...", args)
    
    result = fetch_transcript(
        ticker=args.ticker,
        year=args.year,
        quarter=args.quarter,
        verbose=args.verbose,
    )

    if args.json:
        emit_json({"ok": True, **result})
    else:
        print(f"# {result['title']}")
        if result["date"]:
            print(f"Date: {result['date']}")
        print(f"URL: {result['url']}")
        print(f"Sections: {result['section_count']}")
        print("=" * 60)
        print(result["full_text"])


def cmd_list(args):
    """List available transcripts for a ticker."""
    import httpx
    from bs4 import BeautifulSoup

    url = f"{BASE_URL}/{args.ticker.upper()}/transcripts"
    _log(f"Listing transcripts for {args.ticker.upper()}...", args)

    def do_fetch():
        with httpx.Client(timeout=30, follow_redirects=True, headers=HEADERS) as client:
            resp = client.get(url)
            resp.raise_for_status()
            return resp.text

    html = _retry_call(do_fetch)
    soup = BeautifulSoup(html, "lxml")

    transcripts = []
    # Directory is inside a <nav class="scrollbar-custom ...">
    nav = soup.find("nav", class_=lambda c: c and "scrollbar-custom" in c)
    search_root = nav if nav else soup
    h3s = search_root.find_all("h3")
    for h3 in h3s:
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
            quarter_text = ps[0].get_text(strip=True) if len(ps) > 0 else ""
            date_text = ps[1].get_text(strip=True) if len(ps) > 1 else ""
            
            # Extract quarter number
            q_match = re.search(r"(\d)", quarter_text)
            quarter = int(q_match.group(1)) if q_match else 0
            
            transcripts.append({
                "year": year,
                "quarter": quarter,
                "quarter_label": quarter_text,
                "date": date_text,
                "url": f"https://www.roic.ai{href}" if href.startswith("/") else href,
            })

    if args.json:
        emit_json({"ok": True, "ticker": args.ticker.upper(), "transcripts": transcripts, "count": len(transcripts)})
    else:
        print(f"Transcripts for {args.ticker.upper()} ({len(transcripts)} found):")
        print("-" * 50)
        current_year = None
        for t in transcripts:
            if t["year"] != current_year:
                current_year = t["year"]
                print(f"\n  {current_year}:")
            print(f"    Q{t['quarter']}  {t['date']:>8}  {t['url']}")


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

    # Live test: fetch AAPL Q4 2024 (a well-known transcript)
    def live_test():
        result = fetch_transcript("AAPL", 2024, 4)
        assert result["sections"], "No sections parsed"
        assert len(result["sections"]) > 3, f"Only {len(result['sections'])} sections (expected >3)"
        assert result["title"], "No title found"

    run_check("live-fetch-AAPL-Q4-2024", live_test)

    ok = all(c.get("ok") for c in checks)
    payload = {
        "ok": ok,
        "checks": checks,
        "meta": {"version": TEMPLATE_VERSION, "ts": datetime.now().isoformat(timespec="seconds")},
    }

    if args.json:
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
    parser = argparse.ArgumentParser(
        description="Fetch earnings call transcripts from roic.ai"
    )
    parser.add_argument("--json", action="store_true", help="Output machine-readable JSON")
    parser.add_argument("--verbose", action="store_true", help="Verbose logs")
    parser.add_argument("--quiet", action="store_true", help="Suppress non-error logs")
    parser.add_argument("--version", action="version", version=TEMPLATE_VERSION)

    subparsers = parser.add_subparsers(dest="command", required=True)

    # Common args helper
    def add_common(p):
        p.add_argument("--json", action="store_true", help="Output machine-readable JSON")
        p.add_argument("--verbose", action="store_true", help="Verbose logs")
        p.add_argument("--quiet", action="store_true", help="Suppress non-error logs")

    # fetch
    p_fetch = subparsers.add_parser("fetch", help="Fetch a specific transcript")
    p_fetch.add_argument("--ticker", "-t", required=True, help="Stock ticker (e.g. AAPL, SE, MSFT)")
    p_fetch.add_argument("--year", "-y", type=int, required=True, help="Fiscal year (e.g. 2025)")
    p_fetch.add_argument("--quarter", "-q", type=int, required=True, choices=[1, 2, 3, 4], help="Quarter (1-4)")
    add_common(p_fetch)
    p_fetch.set_defaults(func=cmd_fetch)

    # list
    p_list = subparsers.add_parser("list", help="List available transcripts for a ticker")
    p_list.add_argument("--ticker", "-t", required=True, help="Stock ticker")
    add_common(p_list)
    p_list.set_defaults(func=cmd_list)

    # self-test
    p_test = subparsers.add_parser("self-test", help="Run health checks")
    add_common(p_test)
    p_test.set_defaults(func=cmd_self_test)

    args = parser.parse_args()
    try:
        args.func(args)
    except Exception as e:
        print_error("Error", e, as_json=getattr(args, "json", False))
        sys.exit(1)


if __name__ == "__main__":
    main()
