#!/usr/bin/env python3
"""pathlib-compatible vault paths backed by the Obsidian MCP bridge.

Drop-in for the subset of pathlib.Path used by the flywheel scripts:
  /  str  name  parent  parts  relative_to  exists  is_dir  is_file
  read_text  write_text  glob  rglob  iterdir  stat  mkdir  open

Non-vault paths (git, MEMORY.md, local caches) must stay on real pathlib.Path.

Hidden dotfiles are invisible to Obsidian's REST/MCP API; use visible names
for machine-managed JSON snapshots inside the vault.
"""

from __future__ import annotations

import fnmatch
import io
import os
from types import SimpleNamespace
from typing import Iterator

from vault_mcp import VaultMCP, VaultMCPError, normalize_path

_CLIENT: VaultMCP | None = None


def client() -> VaultMCP:
    global _CLIENT
    if _CLIENT is None:
        _CLIENT = VaultMCP()
    return _CLIENT


class RelativePath:
    """Small stand-in for Path.relative_to() results used by lint scripts."""

    def __init__(self, value: str):
        self.value = value.strip("/")
        self.parts = tuple(self.value.split("/")) if self.value else ()

    def __str__(self) -> str:
        return self.value

    def __repr__(self) -> str:
        return f"RelativePath({self.value!r})"


class VaultPath:
    """A vault-relative path whose I/O goes through MCP."""

    def __init__(self, path: str | os.PathLike | "VaultPath" = ""):
        if isinstance(path, VaultPath):
            path = str(path)
        self.value = normalize_path(str(path))

    def __truediv__(self, other: str | os.PathLike) -> "VaultPath":
        return VaultPath((self.value + "/" + str(other).strip("/")).strip("/"))

    def __rtruediv__(self, other: str | os.PathLike) -> "VaultPath":
        return VaultPath(other) / self.value

    def __str__(self) -> str:
        return self.value

    def __repr__(self) -> str:
        return f"VaultPath({self.value!r})"

    def __eq__(self, other: object) -> bool:
        return isinstance(other, (VaultPath, str)) and str(self) == normalize_path(str(other))

    def __lt__(self, other: "VaultPath") -> bool:
        return str(self) < str(other)

    def __hash__(self) -> int:
        return hash(str(self))

    @property
    def name(self) -> str:
        return self.value.rsplit("/", 1)[-1] if self.value else ""

    @property
    def suffix(self) -> str:
        return os.path.splitext(self.name)[1]

    @property
    def stem(self) -> str:
        suffix = self.suffix
        return self.name[:-len(suffix)] if suffix else self.name

    @property
    def parent(self) -> "VaultPath":
        return VaultPath(self.value.rsplit("/", 1)[0]) if "/" in self.value else VaultPath("")

    @property
    def parts(self) -> tuple[str, ...]:
        return tuple(self.value.split("/")) if self.value else ()

    def relative_to(self, other: "VaultPath") -> RelativePath:
        prefix = str(other).strip("/")
        value = self.value
        if prefix and value.startswith(prefix + "/"):
            value = value[len(prefix) + 1:]
        return RelativePath(value)

    # ── filesystem-like operations ──────────────────────────────────────
    def _parent_listing(self) -> set[str]:
        try:
            result = client().list(str(self.parent))
        except VaultMCPError:
            return set()
        if not isinstance(result, dict):
            return set()
        return {str(x) for x in result.get("files", [])}

    def exists(self) -> bool:
        if not self.value:
            return True
        entries = self._parent_listing()
        return self.name in entries or (self.name + "/") in entries

    def is_dir(self) -> bool:
        if not self.value:
            return True
        return (self.name + "/") in self._parent_listing()

    def is_file(self) -> bool:
        return self.name in self._parent_listing()

    def read_text(self, encoding: str | None = None,
                  errors: str | None = None) -> str:
        return client().read_text(self.value)

    def write_text(self, data: str, encoding: str | None = None,
                   errors: str | None = None) -> int:
        client().write(self.value, str(data))
        return len(str(data))

    def append_text(self, data: str) -> int:
        client().append(self.value, str(data))
        return len(str(data))

    def iterdir(self) -> Iterator["VaultPath"]:
        result = client().list(self.value)
        if isinstance(result, dict):
            for name in result.get("files", []):
                yield self / str(name).rstrip("/")

    def glob(self, pattern: str) -> list["VaultPath"]:
        """Match children; supports subdir patterns like Path.glob('trends/*.md')."""
        if "/" in pattern:
            prefix = (self.value + "/") if self.value else ""
            return [
                VaultPath(p)
                for p in client().walk(self.value, suffixes=())
                if fnmatch.fnmatch(p[len(prefix):] if p.startswith(prefix) else p, pattern)
            ]
        return [p for p in self.iterdir() if fnmatch.fnmatch(p.name, pattern)]

    def rglob(self, pattern: str) -> list["VaultPath"]:
        """Recursive match on basename, mirroring Path.rglob('*.md')."""
        if "/" in pattern:
            results = []
            for rel in client().walk(self.value, suffixes=()):
                if fnmatch.fnmatch(rel, pattern):
                    results.append(VaultPath(rel))
            return results
        suffix = pattern[1:] if pattern.startswith("*") else pattern
        paths = client().walk(self.value, suffixes=(suffix,) if suffix.startswith(".") else ())
        if suffix and not suffix.startswith("."):
            paths = [p for p in paths if fnmatch.fnmatch(p.rsplit("/", 1)[-1], pattern)]
        return [VaultPath(p) for p in paths]

    def walk(self) -> list["VaultPath"]:
        return [VaultPath(p) for p in client().walk(self.value, suffixes=())]

    def stat(self) -> SimpleNamespace:
        if self.is_dir():
            return SimpleNamespace(st_mtime=0, st_size=0)
        st = client().stat(self.value)
        return SimpleNamespace(
            st_mtime=st.get("mtime", 0) / 1000 if st.get("mtime", 0) > 1e12 else st.get("mtime", 0),
            st_size=st.get("size", 0),
        )

    def mkdir(self, parents: bool = False, exist_ok: bool = False) -> None:
        # vault_write creates parent directories implicitly; no-op for parity.
        return None

    def open(self, mode: str = "r", encoding: str | None = None,
             errors: str | None = None) -> io.StringIO:
        if "r" in mode:
            return io.StringIO(self.read_text(encoding, errors))
        if "w" in mode or "a" in mode:
            stream = io.StringIO()
            target = self
            append = "a" in mode

            def _flush() -> None:
                if append:
                    target.append_text(stream.getvalue())
                else:
                    target.write_text(stream.getvalue())

            stream.close = _flush  # type: ignore[method-assign]
            return stream
        raise ValueError(f"unsupported mode: {mode}")
