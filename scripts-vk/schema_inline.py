#!/usr/bin/env python3
"""Inline Schema v2 normalization with Obsidian MCP writes.

Future syncs call write_note() instead of Path.write_text() so every note is
normalized to Schema v2 and written through the VaultPath MCP bridge at the
moment of creation. Hidden dotfiles (indexes, caches) stay filesystem-only.
"""
import importlib.util
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vault_mcp_path import VaultPath

VAULT = Path('/Users/admin/Documents/Obsidian Vault')
V = VaultPath(str(VAULT))

_spec = importlib.util.spec_from_file_location(
    'schema_final_pass', str(Path(__file__).resolve().parent / 'vault-schema-final-pass.py'))
_final = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_final)


def rel_of(path) -> str:
    if isinstance(path, Path):
        return str(path.relative_to(VAULT))
    return str(path)


def normalize(rel: str, text: str) -> str:
    """Return Schema-v2-normalized text without writing."""
    new, _ = _final.remediate(rel, text, {}, Counter(), [], False)
    return new


def read_note(path) -> str:
    return (V / rel_of(path)).read_text(encoding='utf-8')


def write_note(path, text: str, apply_schema: bool = True) -> None:
    """Normalize then write via Obsidian MCP."""
    rel = rel_of(path)
    if apply_schema:
        text = normalize(rel, text)
    (V / rel).write_text(text, encoding='utf-8')


def exists(path) -> bool:
    return (V / rel_of(path)).exists()
