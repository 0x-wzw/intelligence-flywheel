#!/usr/bin/env python3
"""Vault daily maintenance script — run by cron jobs.

Creates daily note if missing, checks vault health, runs Obliviarch consolidation.
Uses local t4-agent model for all inference to avoid cloud costs.
"""
import json
import os
import subprocess
import sys
from datetime import datetime

from hermes_feeds import frontmatter_block
from vault_mcp_path import VaultPath

VAULT = VaultPath("/Users/admin/Documents/Obsidian Vault")
DAILY_DIR = VAULT / "Daily"
SYSTEM_DIR = VAULT / "System"
WIKI_DIR = VAULT / "System" / "Wiki"
HEALTH_LOG = VAULT / "System" / "vault-health.json"


def ensure_daily_note():
    """Create today's daily note if it doesn't exist."""
    today = datetime.now().strftime("%Y-%m-%d")
    daily_path = DAILY_DIR / f"{today}.md"
    if daily_path.exists():
        return f"Daily note exists: {today}"
    fm = frontmatter_block(
        today,
        ["daily"],
        note_type="daily",
        status="unprocessed",
        domain="knowledge",
        extra={"date": today},
    )
    daily_path.write_text(
        fm + "\n"
        "# " + today + "\n\n"
        "## Tasks\n\n## Notes\n\n## Log\n"
    )
    return f"Created daily note: {today}"


def check_vault_health():
    """Basic vault health check."""
    issues = []
    if not VAULT.is_dir():
        issues.append("Vault root missing")
    if not DAILY_DIR.is_dir():
        issues.append("Daily dir missing")
    if not SYSTEM_DIR.is_dir():
        issues.append("System dir missing")
    return issues if issues else ["OK"]


def run_obliviarch():
    """Run Obliviarch consolidation if script exists.

    The unified consolidation script lives in the profile scripts dir (not the
    vault root, which never carried an obliviarch.py). Its main() takes no CLI
    args, so invoke it directly.

    FS exception: its private state lives in the hidden .obliviarch/ directory,
    which Obsidian's REST/MCP API cannot address. Visible vault I/O in this
    daily script still goes through MCP.
    """
    script = os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        "obliviarch-unified.py",
    )
    if not os.path.exists(script):
        return "Obliviarch not found"
    try:
        result = subprocess.run(
            [sys.executable, script],
            capture_output=True, text=True, timeout=300,
        )
        return result.stdout.strip()[:500] if result.returncode == 0 else f"Error: {result.stderr.strip()[:200]}"
    except Exception as e:
        return f"Failed: {e}"


def main():
    daily = ensure_daily_note()
    health = check_vault_health()
    obliviarch = run_obliviarch()

    results = {
        "timestamp": datetime.now().isoformat(),
        "daily_note": daily,
        "health": health,
        "obliviarch": obliviarch,
    }
    HEALTH_LOG.write_text(json.dumps(results, indent=2))

    # Print a clean summary for Telegram delivery (no-agent mode)
    print(f"📋 Vault Daily — {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    print(f"  📄 {daily}")
    print(f"  🩺 Health: {'✅ OK' if health == ['OK'] else '⚠️ ' + ', '.join(health)}")
    print(f"  🤖 Obliviarch: {obliviarch}")
    return 0 if health == ["OK"] else 1


if __name__ == "__main__":
    sys.exit(main())
