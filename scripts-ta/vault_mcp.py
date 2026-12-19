#!/usr/bin/env python3
"""Stdlib-only MCP bridge for the Obsidian vault.

Routes vault reads/writes through the Obsidian Local REST API MCP endpoint
(configured as the Hermes MCP server ``obsidian``) instead of touching the
vault directory directly.

Env (all optional):
    OBSIDIAN_API_KEY        bearer token; loaded from ~/.hermes/.env if unset
    OBSIDIAN_MCP_URL        default https://127.0.0.1:27124/mcp/
    OBSIDIAN_MCP_URLS       comma-separated failover endpoints, tried in order
    OBSIDIAN_MCP_TIMEOUT    per-request timeout in seconds (default 20)
    OBSIDIAN_MCP_RETRIES    retries per endpoint for transient errors (default 3)
    OBSIDIAN_MCP_VERIFY_WRITE   set to 1 to read back every write and compare

Writes stay on MCP. The client is lazy (constructing it does not require a live
bridge), retries transient transport failures with backoff, and can fail over
between endpoints. ``write_many()`` reuses one session for a batch of notes and
returns per-note failures instead of aborting the whole batch.

CLI examples:
    python3 vault_mcp.py test
    python3 vault_mcp.py read System/Wiki/index.md
    python3 vault_mcp.py list System
    python3 vault_mcp.py walk Knowledge/00-Raw --limit 20
    python3 vault_mcp.py search "schema v2"
    python3 vault_mcp.py stat System/Wiki/index.md
    echo "body" | python3 vault_mcp.py write System/_generated/note.md
"""

from __future__ import annotations

import argparse
import json
import os
import random
import ssl
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

VAULT_ROOT = Path("/Users/admin/Documents/Obsidian Vault")
DEFAULT_URL = "https://127.0.0.1:27124/mcp/"
DEFAULT_CA = Path.home() / ".hermes/certs/obsidian-local-rest-api.crt"
ENV_FILE = Path.home() / ".hermes/.env"
PROTOCOL = "2025-03-26"
RETRYABLE_STATUS = {408, 425, 429, 500, 502, 503, 504}


class VaultMCPError(OSError):
    """Raised for MCP transport, protocol, or tool errors.

    Subclasses OSError so migrated scripts' existing "optional file missing"
    handlers keep working when a vault_read returns File not found.
    """


def _env_token() -> str:
    """Resolve the bearer token without ever echoing it."""
    token = os.environ.get("OBSIDIAN_API_KEY")
    if token:
        return token.strip()
    try:
        for line in ENV_FILE.read_text().splitlines():
            if line.startswith("OBSIDIAN_API_KEY="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    except OSError:
        pass
    raise VaultMCPError("OBSIDIAN_API_KEY is missing from env and ~/.hermes/.env")


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    try:
        return max(0, int(os.environ.get(name, "") or default))
    except ValueError:
        return default


def _verify_writes() -> bool:
    return os.environ.get("OBSIDIAN_MCP_VERIFY_WRITE", "").strip().lower() in {
        "1", "true", "yes", "on"
    }


def normalize_path(path: str | Path) -> str:
    """Accept absolute vault paths or vault-relative paths; return relative."""
    raw = str(path).strip()
    root = str(VAULT_ROOT)
    if raw.startswith(root + "/"):
        raw = raw[len(root):]
    elif raw == root:
        raw = ""
    text = raw.strip().strip("/")
    parts = []
    for part in text.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if parts:
                parts.pop()
        else:
            parts.append(part)
    return "/".join(parts)


def _parse_sse(body: str):
    """Yield JSON-RPC messages from an SSE or plain-JSON response."""
    data_lines = [line[6:] for line in body.splitlines() if line.startswith("data: ")]
    if data_lines:
        for line in data_lines:
            if line.strip() and line.strip() != "[DONE]":
                try:
                    yield json.loads(line)
                except json.JSONDecodeError:
                    pass
    else:
        try:
            yield json.loads(body)
        except json.JSONDecodeError:
            pass


class VaultMCP:
    """Resilient, session-keeping MCP client for vault tool calls."""

    def __init__(self, url: str | None = None, token: str | None = None,
                 ca: str | os.PathLike | None = None, timeout: float | None = None,
                 retries: int | None = None, urls: list[str] | str | None = None):
        configured = urls if urls is not None else os.environ.get("OBSIDIAN_MCP_URLS", "")
        if isinstance(configured, str):
            configured = [u.strip() for u in configured.split(",") if u.strip()]
        if configured:
            endpoints = list(configured)
        else:
            endpoints = [url or os.environ.get("OBSIDIAN_MCP_URL", DEFAULT_URL)]
        self.urls = endpoints
        self.url = endpoints[0]
        self.token = token or _env_token()
        ca_path = str(ca or os.environ.get("OBSIDIAN_MCP_CA", DEFAULT_CA))
        self.ctx = ssl.create_default_context(cafile=ca_path)
        self.timeout = timeout if timeout is not None else _env_float("OBSIDIAN_MCP_TIMEOUT", 20)
        self.retries = retries if retries is not None else _env_int("OBSIDIAN_MCP_RETRIES", 3)
        self.session_id: str | None = None
        self._id = 0
        self._initialized = False
        # Lazy: constructing a client must not require a live bridge. Scripts
        # can build one before the MCP server starts and still write later.

    def _post(self, payload: dict, retries: int | None = None) -> tuple[str | None, list[dict]]:
        headers = {
            "Authorization": "Bearer " + self.token,
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        body = json.dumps(payload).encode()
        attempts = self.retries if retries is None else retries
        last: VaultMCPError | None = None
        for attempt in range(attempts + 1):
            for url in self.urls:
                if url != self.url:
                    # A session id belongs to one MCP endpoint.
                    self.url = url
                    self.session_id = None
                    self._initialized = False
                request_headers = dict(headers)
                if self.session_id:
                    request_headers["mcp-session-id"] = self.session_id
                req = urllib.request.Request(url, data=body, headers=request_headers, method="POST")
                try:
                    with urllib.request.urlopen(req, context=self.ctx, timeout=self.timeout) as resp:
                        sid = resp.headers.get("mcp-session-id") or self.session_id
                        messages = list(_parse_sse(resp.read().decode("utf-8", "replace")))
                        return sid, messages
                except urllib.error.HTTPError as exc:
                    detail = exc.read().decode("utf-8", "replace")[:300]
                    err = VaultMCPError(f"MCP HTTP {exc.code}: {detail}")
                    if exc.code not in RETRYABLE_STATUS:
                        raise err from exc
                    last = err
                except (urllib.error.URLError, TimeoutError, OSError) as exc:
                    reason = getattr(exc, "reason", exc)
                    last = VaultMCPError(f"MCP unreachable ({url}): {reason}")
            if attempt < attempts:
                time.sleep(min(4.0, 0.3 * (2 ** attempt)) + random.random() * 0.3)
        raise last or VaultMCPError("MCP request failed")

    def ensure_initialized(self) -> None:
        """Initialize the MCP session on first use, with failover and retries."""
        if self._initialized:
            return
        self._id += 1
        sid, messages = self._post({
            "jsonrpc": "2.0", "id": self._id, "method": "initialize",
            "params": {
                "protocolVersion": PROTOCOL,
                "capabilities": {},
                "clientInfo": {"name": "hermes-vault-mcp-bridge", "version": "2.0"},
            },
        })
        self.session_id = sid
        if not any("result" in m for m in messages):
            raise VaultMCPError("MCP initialize returned no result")
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self._initialized = True

    def call(self, tool: str, *, _retries: int | None = None, **args):
        """Call an MCP tool; return parsed JSON when possible, else raw text.

        ``_retries=0`` disables transport retries for non-idempotent tools
        such as vault_append, where a lost response must be recovered by the
        caller instead of blindly repeated.
        """
        self.ensure_initialized()
        for attempt in (0, 1):
            self._id += 1
            try:
                _, messages = self._post({
                    "jsonrpc": "2.0", "id": self._id, "method": "tools/call",
                    "params": {"name": tool, "arguments": args},
                }, retries=_retries)
                break
            except VaultMCPError as exc:
                if attempt == 0 and (
                    "HTTP 400" in str(exc) or "HTTP 404" in str(exc)
                ):
                    self.session_id = None
                    self._initialized = False
                    self.ensure_initialized()
                    continue
                raise
        else:
            raise VaultMCPError(f"MCP tool {tool} failed after session retry")

        for message in messages:
            if message.get("id") != self._id:
                continue
            if "error" in message:
                raise VaultMCPError(f"MCP {tool}: {message['error']}")
            result = message.get("result", {})
            if result.get("isError"):
                text = "".join(c.get("text", "") for c in result.get("content", []))
                raise VaultMCPError(f"MCP tool {tool}: {text[:500]}")
            texts = [c.get("text", "") for c in result.get("content", [])
                     if c.get("type") == "text"]
            raw = "\n".join(texts)
            try:
                return json.loads(raw)
            except (json.JSONDecodeError, TypeError):
                return raw
        raise VaultMCPError(f"MCP tool {tool} returned no matching response")

    # ── Vault convenience API ────────────────────────────────────────────
    def read(self, path: str | Path) -> dict:
        return self.call("vault_read", path=normalize_path(path))

    def read_text(self, path: str | Path) -> str:
        result = self.read(path)
        if isinstance(result, dict) and "content" in result:
            return result["content"]
        return str(result)

    def write(self, path: str | Path, content: str):
        """Write a whole note. Retries are safe: the write replaces the file."""
        rel = normalize_path(path)
        result = self.call("vault_write", path=rel, content=content)
        if _verify_writes():
            actual = self.read_text(rel).replace("\r\n", "\n")
            if actual != content.replace("\r\n", "\n"):
                raise VaultMCPError(
                    f"MCP write verification failed for {rel}: "
                    f"{len(actual)} vs {len(content)} chars"
                )
        return result

    def append(self, path: str | Path, content: str):
        """Append to a note; recover from a lost response without duplicating."""
        rel = normalize_path(path)
        try:
            # No blind transport retry: a lost response could append twice.
            return self.call("vault_append", _retries=0, path=rel, content=content)
        except VaultMCPError:
            # The server may have applied the append before the connection
            # died. If the content is already at the end, treat it as done.
            try:
                if self.read_text(rel).endswith(content):
                    return True
            except VaultMCPError:
                pass
            raise

    def write_many(self, notes, *, stop_on_error: bool = False):
        """Write a batch over one session.

        ``notes`` items are ``(path, content)`` tuples or dicts with those keys.
        Returns ``(written, failures)`` so one bad note does not discard the
        rest of a producer's work.
        """
        written: list[str] = []
        failures: list[tuple[str, str]] = []
        for item in notes:
            path, content = (item["path"], item["content"]) if isinstance(item, dict) else item
            rel = normalize_path(path)
            try:
                self.write(rel, content)
                written.append(rel)
            except VaultMCPError as exc:
                failures.append((rel, str(exc)))
                if stop_on_error:
                    break
        return written, failures

    def patch(self, path: str | Path, target_type: str, target: str,
              operation: str, **extra):
        """Structured single-note edit (preferred over read+write for updates)."""
        args = {"path": normalize_path(path), "targetType": target_type,
                "target": target, "operation": operation}
        args.update(extra)
        return self.call("vault_patch", **args)

    def delete(self, path: str | Path, permanent: bool = False):
        return self.call("vault_delete", path=normalize_path(path),
                         permanent=permanent)

    def move(self, path: str | Path, destination: str, allow_overwrite: bool = False):
        return self.call("vault_move", path=normalize_path(path),
                         destination=normalize_path(destination),
                         allowOverwrite=allow_overwrite)

    def copy(self, path: str | Path, destination: str, allow_overwrite: bool = False):
        return self.call("vault_copy", path=normalize_path(path),
                         destination=normalize_path(destination),
                         allowOverwrite=allow_overwrite)

    def list(self, path: str | Path = "") -> dict:
        return self.call("vault_list", path=normalize_path(path))

    def walk(self, prefix: str = "", suffixes: tuple[str, ...] = (".md",)) -> list[str]:
        """Recursive file listing via vault_list + client-side filtering.

        Returns vault-relative paths. vault_read supplies mtime/size when needed.
        """
        found: list[str] = []
        pending = [normalize_path(prefix)]
        while pending:
            directory = pending.pop()
            result = self.list(directory)
            if not isinstance(result, dict):
                continue
            for name in result.get("files", []):
                name = str(name)
                if name.endswith("/"):
                    pending.append(f"{directory}/{name.rstrip('/')}".strip("/"))
                elif not suffixes or name.endswith(suffixes):
                    found.append(f"{directory}/{name}".strip("/"))
        return sorted(found)

    def stat(self, path: str | Path) -> dict:
        result = self.read(path)
        return result.get("stat", {}) if isinstance(result, dict) else {}

    def search_simple(self, query: str, context_length: int | None = None):
        args = {"query": query}
        if context_length is not None:
            args["contextLength"] = context_length
        return self.call("search_simple", **args)

    def search_query(self, query: dict | str):
        return self.call("search_query", query=query)

    def tags(self):
        return self.call("tag_list")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("test", help="initialize and list tools")
    p = sub.add_parser("read"); p.add_argument("path")
    p = sub.add_parser("list"); p.add_argument("path", nargs="?", default="")
    p = sub.add_parser("walk"); p.add_argument("path", nargs="?", default="")
    p.add_argument("--limit", type=int, default=0)
    p = sub.add_parser("search"); p.add_argument("query")
    p = sub.add_parser("stat"); p.add_argument("path")
    p = sub.add_parser("write"); p.add_argument("path")
    p = sub.add_parser("append"); p.add_argument("path")
    p.add_argument("--content", help="content (default: read stdin)")
    p = sub.add_parser("delete"); p.add_argument("path")
    p.add_argument("--permanent", action="store_true")
    args = parser.parse_args(argv)

    try:
        client = VaultMCP()
        if args.command == "test":
            client.ensure_initialized()
            print("connected to " + client.url)
            print("session " + str(client.session_id)[:8] + "…")
            print("root " + json.dumps(client.list(""))[:300])
        elif args.command == "read":
            sys.stdout.write(client.read_text(args.path))
        elif args.command == "list":
            print(json.dumps(client.list(args.path), indent=2))
        elif args.command == "walk":
            paths = client.walk(args.path)
            if args.limit:
                paths = paths[:args.limit]
            print("\n".join(paths))
        elif args.command == "search":
            print(json.dumps(client.search_simple(args.query), indent=2)[:5000])
        elif args.command == "stat":
            print(json.dumps(client.stat(args.path), indent=2))
        elif args.command in ("write", "append"):
            content = args.content if args.content is not None else sys.stdin.read()
            getattr(client, args.command)(args.path, content)
            print(f"{args.command} ok: {normalize_path(args.path)}")
        elif args.command == "delete":
            client.delete(args.path, args.permanent)
            print("deleted: " + normalize_path(args.path))
        return 0
    except VaultMCPError as exc:
        print(f"vault_mcp: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
