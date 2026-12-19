#!/usr/bin/env python3
"""
Push daily intelligence from the local vault to Cloudflare KV for intelligence.teoh.my.

Reads the latest trend files from Knowledge/00-Raw/trends/, assembles them into
the daily-insights JSON structure the worker expects, and writes to KV via the
Cloudflare API.

Run daily after the trend crons finish (e.g. 06:00, after the last trend at 05:00).
"""

import argparse
import json
import os
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from vault_mcp_path import VaultPath

VAULT = VaultPath(os.environ.get("OBSIDIAN_VAULT_PATH", str(Path.home() / "Documents" / "Obsidian Vault")))
TRENDS_DIR = VAULT / "Knowledge" / "00-Raw" / "trends"
# FS exception: Cloudflare KV + the local ~/.hermes/.env credential file are
# external state, not vault markdown/JSON; they stay on the filesystem.

CF_ACCOUNT_ID = os.environ.get("CLOUDFLARE_ACCOUNT_ID", "")
CF_API_TOKEN = os.environ.get("CLOUDFLARE_API_TOKEN", "")
KV_NAMESPACE_ID = "07079ee6e9d44315b117d966fb9f8477"

CATEGORY_MAP = {
    "ai-science-investment": "🔬 Research Papers",
    "market-intelligence": "📡 Market Intelligence",
    "market-trends": "📊 Market Trends",
    "csuite-leadership": "👔 C-Suite Leadership",
    "fnb": "🍔 F&B & Consumer",
    "hospitality": "🏨 Hospitality & Healthcare",
    "property-infra-energy": "🏗️ Property & Infrastructure",
    "alphasignal-digest": "⚡ AlphaSignal",
}

# Producers that write to Knowledge/00-Raw/ root instead of trends/
ROOT_LEVEL_PREFIXES = {"alphasignal-digest", "market-intelligence", "venture-news"}


def find_latest_trends() -> dict[str, VaultPath]:
    """Find the latest trend file for each category (module-level `today` wins)."""
    latest: dict[str, VaultPath] = {}

    for prefix in CATEGORY_MAP:
        # Try both naming conventions: prefix-trends-YYYY-MM-DD.md and prefix-YYYY-MM-DD.md
        for pattern in [f"{prefix}-trends-{today.isoformat()}.md", f"{prefix}-{today.isoformat()}.md"]:
            fpath = TRENDS_DIR / pattern
            if fpath.exists():
                latest[prefix] = fpath
                break
        else:
            # Root-level producers (alphasignal-digest, market-intelligence, venture-news)
            if prefix in ROOT_LEVEL_PREFIXES:
                for pattern in [f"{prefix}-{today.isoformat()}.md", f"{prefix}-trends-{today.isoformat()}.md"]:
                    fpath = VAULT / "Knowledge" / "00-Raw" / pattern
                    if fpath.exists():
                        latest[prefix] = fpath
                        break

    return latest


def parse_trend_file(path: VaultPath) -> list[dict[str, str]]:
    """Parse a trend markdown file into article entries."""
    text = path.read_text(encoding="utf-8", errors="replace")

    # Strip frontmatter
    text = re.sub(r"^---\s*\n.*?\n---\s*\n", "", text, count=1, flags=re.DOTALL)

    articles: list[dict[str, str]] = []
    lines = text.split("\n")
    current_section = "General"

    for line in lines:
        # Section headers: ## 🏷️ Section Name
        section_match = re.match(r"^##\s+(\S.*)", line)
        if section_match:
            current_section = section_match.group(1).strip()
            continue

        # Article lines: - [Title](url) — *source*
        article_match = re.match(r"^- \[([^\]]+)\]\(([^)]+)\)", line)
        if article_match:
            title = article_match.group(1)
            url = article_match.group(2)
            articles.append({
                "title": title,
                "url": url,
                "date": today.isoformat(),
                "source": current_section,
                "summary": "",
            })
            continue

        # Summary lines (continuation after article)
        if articles and line.startswith("  > "):
            summary = line[4:].strip()
            if summary:
                if articles[-1]["summary"]:
                    articles[-1]["summary"] += " " + summary
                else:
                    articles[-1]["summary"] = summary

    return articles


def build_payload(latest_files: dict[str, VaultPath]) -> dict[str, Any]:
    """Build the daily-insights JSON payload."""
    categories = []
    total_articles = 0

    for prefix, fpath in latest_files.items():
        articles = parse_trend_file(fpath)
        if articles:
            categories.append({
                "name": CATEGORY_MAP[prefix],
                "articles": articles,
            })
            total_articles += len(articles)

    return {
        "date": today.isoformat(),
        "generated_at": datetime.utcnow().isoformat(),
        "version": "2.0",
        "categories": categories,
        "summary": {
            "total_articles": total_articles,
            "total_categories": len(categories),
        },
    }


def push_to_kv(key: str, payload: dict[str, Any]) -> bool:
    """Write a JSON payload to Cloudflare KV."""
    if not CF_API_TOKEN or not CF_ACCOUNT_ID:
        print("ERROR: CLOUDFLARE_API_TOKEN and CLOUDFLARE_ACCOUNT_ID must be set", file=sys.stderr)
        return False

    import urllib.request

    url = f"https://api.cloudflare.com/client/v4/accounts/{CF_ACCOUNT_ID}/storage/kv/namespaces/{KV_NAMESPACE_ID}/values/{key}"
    data = json.dumps(payload).encode("utf-8")
    headers = {
        "Authorization": f"Bearer {CF_API_TOKEN}",
        "Content-Type": "application/json",
    }

    req = urllib.request.Request(url, data=data, headers=headers, method="PUT")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            result = json.loads(resp.read())
            if result.get("success"):
                return True
            print(f"  KV API error: {result.get('errors', result)}", file=sys.stderr)
            return False
    except Exception as e:
        print(f"  KV push failed: {e}", file=sys.stderr)
        return False


def push_day(day: date, write_undated: bool) -> bool:
    """Build and push the payload for one date. Returns True if the dated key was written."""
    global today
    today = day
    latest = find_latest_trends()
    if not latest:
        print(f"  No trend files found for {day}. Trend crons may not have run yet.")
        return False

    print(f"  Found {len(latest)} categories:")
    for prefix, fpath in sorted(latest.items()):
        print(f"    {CATEGORY_MAP[prefix]}: {fpath.name}")

    payload = build_payload(latest)
    print(f"  Total articles: {payload['summary']['total_articles']}")
    print(f"  Total categories: {payload['summary']['total_categories']}")

    ok = True
    if write_undated:
        print(f"\n📤 Pushing to KV key 'daily-insights'...")
        if push_to_kv("daily-insights", payload):
            print("  ✅ daily-insights updated")
        else:
            print("  ❌ daily-insights failed")
            ok = False

    key = f"daily-insights-{day.isoformat()}"
    print(f"📤 Pushing to KV key '{key}'...")
    if push_to_kv(key, payload):
        print(f"  ✅ {key} updated")
    else:
        print(f"  ⚠️  {key} failed")
        ok = False
    return ok


def main() -> None:
    global today
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", help="Build the payload for a specific YYYY-MM-DD instead of today")
    parser.add_argument("--backfill", action="store_true", help="Write dated keys for every day in the look-back window that has trend files")
    parser.add_argument("--days", type=int, default=14, help="Look-back window for --backfill (default: 14)")
    args = parser.parse_args()

    if not CF_API_TOKEN:
        # Try loading from .env
        env_file = Path.home() / ".hermes" / ".env"
        if env_file.exists():
            for line in env_file.read_text().splitlines():
                if line.startswith("CLOUDFLARE_API_TOKEN="):
                    globals()["CF_API_TOKEN"] = line.split("=", 1)[1].strip().strip('"')
                elif line.startswith("CLOUDFLARE_ACCOUNT_ID="):
                    globals()["CF_ACCOUNT_ID"] = line.split("=", 1)[1].strip().strip('"')

    if not CF_API_TOKEN:
        print("ERROR: CLOUDFLARE_API_TOKEN not set", file=sys.stderr)
        sys.exit(1)

    if args.backfill:
        written = 0
        for i in range(args.days, -1, -1):
            day = date.today() - timedelta(days=i)
            print(f"\n📡 Backfill {day}...")
            if push_day(day, write_undated=(i == 0)):
                written += 1
        print(f"\n✅ Backfill complete: {written} dated keys written")
        return

    day = date.fromisoformat(args.date) if args.date else date.today()
    print(f"📡 Scanning {TRENDS_DIR} for {day}...")
    if not push_day(day, write_undated=True):
        sys.exit(1)
    print("\n✅ Done. Visit https://intelligence.teoh.my/ to verify.")


if __name__ == "__main__":
    main()
