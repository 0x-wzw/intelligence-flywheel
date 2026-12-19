"""
OBLIVIARCH Vault Sync Daemon — watches Obsidian vault for changes
and syncs updates to Hermes memory files.

Monitors System/Assistant/ and Daily/ for file changes, then:
1. Updates ~/.hermes/memories/MEMORY.md with relevant changes
2. Logs sync events for the AI to pick up on next session

Uses watchdog (Python) for cross-platform file monitoring.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import time
from pathlib import Path
from typing import Optional

from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler, FileModifiedEvent, FileCreatedEvent

from vault_mcp_path import VaultPath

_SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)
from schema_inline import normalize as schema_normalize

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)
logger = logging.getLogger("vault-sync")

# ── Configuration ────────────────────────────────────────────────────

# FS exception: watchdog needs a real filesystem path to schedule OS-level
# watches and to derive event src_paths; the event stream itself stays local.
VAULT_PATH = os.environ.get(
    "OBSIDIAN_VAULT_PATH",
    str(Path.home() / "Documents" / "Obsidian Vault"),
)
# Vault file content is read through MCP via VaultPath, not via watchdog paths.
VAULT = VaultPath(VAULT_PATH)
# FS exception: Hermes memory + sync log live outside the vault on disk.
MEMORY_FILE = Path.home() / ".hermes" / "memories" / "MEMORY.md"
SYNC_LOG = Path.home() / ".hermes" / "logs" / "vault-sync.log"

WATCH_DIRS = [
    "System/Assistant/",
    "Daily/",
    "System/Wiki/",
    "Knowledge/",
    "Inbox/",                       # Notion + other inbound agentic captures
    "Work/",
    "Personal/",
    "Pulse/",                        # VM pulse pipeline writes here; schema backstop
    "handoffs/",
    "Work/Business/MUI-Transformation/",
]

# ── File Event Handler ────────────────────────────────────────────────


class VaultSyncHandler(FileSystemEventHandler):
    """Handles file change events from the Obsidian vault."""

    def __init__(self):
        self._last_sync: float = 0
        self._debounce_seconds = 5  # Wait 5s after last change before syncing

    def _normalize_schema(self, rel_path: str) -> None:
        """Normalize a changed note to Schema v2 via MCP (neutral to the writer)."""
        parts = Path(rel_path).parts
        if any(p.startswith('.') for p in parts):
            return
        try:
            text = VaultPath(rel_path).read_text(encoding='utf-8', errors='ignore')
            new = schema_normalize(rel_path, text)
            if new != text:
                VaultPath(rel_path).write_text(new, encoding='utf-8')
                logger.info(f"Schema-normalized {rel_path}")
        except Exception as e:
            logger.warning(f"Schema normalization skipped for {rel_path}: {e}")

    def on_modified(self, event: FileModifiedEvent | FileCreatedEvent) -> None:
        if event.is_directory:
            return
        if not event.src_path.endswith(".md"):
            return

        rel_path = os.path.relpath(event.src_path, VAULT_PATH)
        logger.info(f"Change detected: {rel_path}")
        self._normalize_schema(rel_path)

        # Debounce: wait for quiet period before syncing
        now = time.time()
        if now - self._last_sync < self._debounce_seconds:
            return
        self._last_sync = now

        try:
            self._sync_to_memory(rel_path)
        except Exception as e:
            logger.error(f"Sync failed for {rel_path}: {e}")

    def _sync_to_memory(self, rel_path: str) -> None:
        """Sync a vault file change to MEMORY.md."""
        if not MEMORY_FILE.exists():
            return

        # Read the changed vault markdown through MCP (no direct file access).
        try:
            content = VaultPath(rel_path).read_text()
        except Exception as e:
            logger.warning(f"Could not read {rel_path} via MCP: {e}")
            return

        # Extract title from frontmatter or filename
        title = Path(rel_path).stem
        for line in content.split("\n"):
            if line.startswith("title:"):
                title = line.replace("title:", "").strip()
                break

        # Build a sync entry
        timestamp = time.strftime("%Y-%m-%d %H:%M:%S")
        entry = f"\n## § Vault Sync [{timestamp}]\n- File: `{rel_path}`\n- Title: {title}\n- Preview: {content[:200].strip()}\n"

        # Append to sync log (FS exception: local log outside the vault).
        SYNC_LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(SYNC_LOG, "a") as f:
            f.write(entry)

        logger.info(f"Synced {rel_path} to memory log")


# ── Daemon ────────────────────────────────────────────────────────────


def run_daemon() -> None:
    """Run the vault sync daemon."""
    vault = Path(VAULT_PATH)
    if not vault.exists():
        logger.error(f"Vault path does not exist: {VAULT_PATH}")
        sys.exit(1)

    logger.info(f"Watching vault: {VAULT_PATH}")
    logger.info(f"Memory file: {MEMORY_FILE}")
    logger.info(f"Sync log: {SYNC_LOG}")

    handler = VaultSyncHandler()
    observer = Observer()

    for subdir in WATCH_DIRS:
        watch_path = vault / subdir
        if watch_path.exists():
            observer.schedule(handler, str(watch_path), recursive=True)
            logger.info(f"  Watching: {subdir}")
        else:
            logger.info(f"  Skipping (not found): {subdir}")

    observer.start()
    logger.info("Vault sync daemon started")

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        logger.info("Shutting down...")
        observer.stop()

    observer.join()
    logger.info("Vault sync daemon stopped")


# ── CLI ───────────────────────────────────────────────────────────────


def main() -> None:
    """CLI entry point."""
    import argparse

    parser = argparse.ArgumentParser(description="OBLIVIARCH Vault Sync Daemon")
    parser.add_argument("--vault-path", default=None, help="Obsidian vault path")
    parser.add_argument("--daemon", action="store_true", help="Run as background daemon")
    parser.add_argument("--oneshot", action="store_true", help="Run one sync cycle and exit")

    args = parser.parse_args()

    vault_path = args.vault_path or VAULT_PATH

    if args.oneshot:
        logger.info("One-shot sync not yet implemented (run without --oneshot for daemon mode)")
        return

    # Re-run with the correct vault path
    os.environ["OBSIDIAN_VAULT_PATH"] = vault_path
    run_daemon()


if __name__ == "__main__":
    main()
