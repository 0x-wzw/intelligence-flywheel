#!/usr/bin/env python3
"""
HERMES INTEGRATED SEMANTIC SEARCH
- Fast indexing of key vault directories
- Auto-retrieval for Obliviarch + MEMORY.md workflows
- Cron-compatible for nightly updates

Usage:
    python3 vault_search_auto.py index       # Incremental update
    python3 vault_search_auto.py search "..."
    python3 vault_search_auto.py context "..."  # For Obliviarch integration
"""

import json
import os
import pickle
import re
import sys
import time
from pathlib import Path
from datetime import datetime
from typing import Dict

import numpy as np

from vault_mcp_path import VaultPath

VAULT = VaultPath("/Users/admin/Documents/Obsidian Vault")
# FS exception: derived pickle index + checkpoint are search state under
# ~/.hermes, not vault markdown/JSON; kept on the filesystem.
INDEX_DIR = Path.home() / ".hermes/vault-index"
INDEX_FILE = INDEX_DIR / "auto_index.pkl"
CHECK_FILE = INDEX_DIR / "auto_checkpoint.json"

# ── Retrieval policy (T09 / T13) ───────────────────────────────────────
# Declarative, tunable ranking policy. Ranking multiplies the base cosine
# similarity by the multiplier selected here; a 0.0 multiplier excludes the
# entry. Keeping this as data (not inline conditionals) means the policy lives
# in one place and is shared with vault_retriever.retrieve_context().
RETRIEVAL_POLICY = {
    # A "raw note" is one whose frontmatter type is `raw_type` OR whose path
    # sits under one of `raw_path_prefixes`.
    "raw_type": "raw",
    "raw_path_prefixes": ("Knowledge/00-Raw/", "Inbox/Notion/"),
    # Unprocessed / archived raw notes are excluded by default (weight 0.0).
    # Set to a small positive float (e.g. 0.15) to down-weight instead.
    "excluded_statuses": {"unprocessed", "archived"},
    "raw_status_weight": 0.0,
    # High-value tiers get a multiplicative score boost.
    "boost_paths": {
        "System/Wiki/": 1.35,
        "Knowledge/30-Distilled/": 1.30,
        "Knowledge/20-Reports/": 1.25,
    },
    # Bulk raw streams get down-weighted rather than restructured.
    "downweight_paths": {
        "Knowledge/00-Raw/trends": 0.55,
        "Knowledge/00-Raw/Documents": 0.55,
        "Inbox/Notion": 0.60,
    },
}


def _index_frontmatter(text: str) -> Dict[str, str]:
    """Parse the flat `type`/`status`/`domain` fields from a note's YAML
    frontmatter. Dependency-free and tolerant of malformed YAML: indexing must
    never fail because of a badly-formed note. Only the three retrieval-
    relevant keys are kept."""
    meta = {"type": "", "status": "", "domain": ""}
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return meta
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if ":" not in line or line.startswith((" ", "-")):
            continue
        key, value = line.split(":", 1)
        key = key.strip()
        if key in meta:
            meta[key] = value.strip().strip("\"'").lower()
    return meta


def score_multiplier(entry: Dict) -> float:
    """Policy multiplier for an index entry; 0.0 means exclude the entry.

    Pure over `path` + optional frontmatter metadata. Legacy pickle entries
    have no meta keys, so they skip status exclusion but still receive path
    boost/down-weight — old indexes stay usable (backward compatible).
    """
    path = str(entry.get("path", "")).replace("\\", "/")
    status = str(entry.get("status", "") or "").lower()
    ntype = str(entry.get("type", "") or "").lower()

    mult = 1.0
    is_raw = (
        ntype == RETRIEVAL_POLICY["raw_type"]
        or any(path.startswith(p) for p in RETRIEVAL_POLICY["raw_path_prefixes"])
    )
    if is_raw and status in RETRIEVAL_POLICY["excluded_statuses"]:
        mult *= RETRIEVAL_POLICY["raw_status_weight"]
        if mult <= 0.0:
            return 0.0

    for prefix, boost in RETRIEVAL_POLICY["boost_paths"].items():
        if path.startswith(prefix):
            mult *= boost
            break

    for prefix, weight in RETRIEVAL_POLICY["downweight_paths"].items():
        if path.startswith(prefix):
            mult *= weight
            break

    return mult

# ── Fast Model Loading ─────────────────────────────────────────────────

_model = None

def load_model():
    global _model
    if _model is None:
        from sentence_transformers import SentenceTransformer
        _model = SentenceTransformer("all-MiniLM-L6-v2")
    return _model

# ── Text Processing ────────────────────────────────────────────────────

def clean(text):
    text = re.sub(r'^---\n.*?\n---\n', '', text, flags=re.DOTALL, count=1)
    text = re.sub(r'\[([^\]]+)\]\([^)]+\)', r'\1', text)
    text = re.sub(r'!\[[^\]]*\]\([^)]+\)', '', text)
    text = re.sub(r'```.*?```', ' ', text, flags=re.DOTALL)
    text = re.sub(r'`[^`]+`', ' ', text)
    text = re.sub(r'\s+', ' ', text)
    return text.strip()

def sentence_chunks(text, max_chars=500, overlap_chars=100):
    """Split text into sentence-level chunks with overlap."""
    if len(text) <= max_chars:
        return [text] if text.strip() else []
    
    sentences = re.split(r'(?<=[.!?])\s+', text)
    chunks = []
    current = []
    current_len = 0
    
    for sent in sentences:
        sent = sent.strip()
        if not sent:
            continue
        
        sent_len = len(sent)
        if current_len + sent_len > max_chars and current:
            # Save current chunk
            chunk_text = ' '.join(current)
            chunks.append(chunk_text)
            
            # Calculate overlap: keep sentences that fit in overlap window
            overlap = []
            overlap_len = 0
            for s in reversed(current):
                if overlap_len + len(s) <= overlap_chars:
                    overlap.insert(0, s)
                    overlap_len += len(s) + 1
                else:
                    break
            current = overlap + [sent]
            current_len = sum(len(s) for s in current) + len(current) - 1
        else:
            current.append(sent)
            current_len += sent_len + 1
    
    if current:
        chunks.append(' '.join(current))
    
    return chunks

def extract_keywords(text):
    """Extract discriminative terms and domain phrases for hybrid search.

    Preserve hyphenated compounds and acronym tokens: treating ``co-living``,
    ``post-quantum``, ``F&B`` or ``CDO`` as generic fragments destroys category
    precision and makes semantically unrelated intelligence co-retrieve.
    """
    text = text.lower()
    phrases = re.findall(
        r"\b(?:ai/ml|f&b|qsr|cdo|cto|cio|agi|tcm|vc/pe|[a-z0-9]+(?:[-/][a-z0-9]+)+)\b",
        text,
    )
    words = re.findall(r'\b[a-z]{4,}\b', text)
    stop_words = {'this', 'that', 'with', 'from', 'they', 'have', 'been', 'were', 'said', 'each', 'which', 'their', 'time', 'would', 'there', 'could', 'other', 'after', 'first', 'never', 'these', 'those', 'being', 'over', 'also', 'back', 'only', 'know', 'take', 'year', 'good', 'some', 'come', 'make', 'well', 'work', 'life', 'even', 'more', 'very', 'when', 'much', 'here', 'than', 'them', 'into', 'just', 'like', 'look', 'down', 'most', 'long', 'find', 'give', 'does', 'made', 'part', 'such', 'keep', 'call', 'came', 'need', 'feel', 'seem', 'turn', 'hand', 'high', 'sure', 'upon', 'head', 'help', 'home', 'side', 'move', 'both', 'five', 'once', 'same', 'must', 'name', 'left', 'done', 'open', 'case', 'show', 'live', 'play', 'went', 'told', 'seen', 'soon', 'took', 'body', 'mind', 'land', 'line', 'kind', 'next', 'word', 'began', 'found', 'heard', 'shall', 'might', 'while', 'three', 'small', 'large', 'great', 'place', 'every', 'under', 'still', 'until', 'since', 'among', 'about', 'above', 'below', 'between', 'through', 'during', 'before', 'generated', 'trends', 'report', 'analysis', 'synthesis', 'implications'}
    ordered = []
    for token in phrases + words:
        if token not in stop_words and token not in ordered:
            ordered.append(token)
    return ordered[:30]

# ── File Discovery ────────────────────────────────────────────────────

# Directories never worth embedding. Everything else in the vault is indexed.
# This used to be an allow-list of six folders, which silently excluded 364 of
# 1026 notes (35%) — all of Work/ except AISED, all of Personal/, and handoffs/.
# The most valuable client work in the vault was unreachable by semantic search,
# and nothing reported the gap because the indexer only ever counted what it
# had been pointed at.
EXCLUDE_DIRS = {
    ".obsidian", ".trash", ".git", ".smart-env", "node_modules", ".obliviarch",
    "System/Backups",    # point-in-time copies; indexing them double-counts content
    "System/_generated", # machine-written reports; embedding them pollutes search
}


def _is_excluded(rel_parts) -> bool:
    if any(p.startswith(".") for p in rel_parts):
        return True
    for i in range(1, len(rel_parts)):
        if "/".join(rel_parts[:i]) in EXCLUDE_DIRS:
            return True
    return rel_parts[0] in EXCLUDE_DIRS


def get_files(checkpoint):
    """Get new/changed files since last index, across the whole vault.

    FS exception: this is a derived-index bulk metadata scan over thousands
    of notes. Going through the MCP bridge here costs several round-trips per
    note (>5 min for the scan alone) and was the reason every rebuild got
    killed mid-flight. Read-only filesystem metadata is equivalent for this
    state; MCP remains the write path for vault notes.
    """
    files = []
    root = Path("/Users/admin/Documents/Obsidian Vault")
    if not root.is_dir():
        # Local mount missing — fall back to the slower MCP-backed walk.
        for f in VAULT.rglob("*"):
            if f.suffix not in {".md", ".txt"} or not f.is_file():
                continue
            rel_path = f.relative_to(VAULT)
            if _is_excluded(rel_path.parts):
                continue
            st = f.stat()
            if st.st_size > 5 * 1024 * 1024:
                continue
            rel = str(rel_path)
            if rel not in checkpoint or checkpoint[rel] < st.st_mtime:
                files.append(f)
        return files

    for path in root.rglob("*"):
        if not path.is_file() or path.suffix not in {".md", ".txt"}:
            continue
        rel_path = path.relative_to(root)
        if _is_excluded(rel_path.parts):
            continue
        st = path.stat()
        if st.st_size > 5 * 1024 * 1024:
            continue
        rel = str(rel_path)
        if rel not in checkpoint or checkpoint[rel] < st.st_mtime:
            # FS exception: skip notes the retrieval policy excludes anyway
            # (raw + unprocessed/archived). They can never surface in search,
            # and they dominate the byte count of the bulk scan. Mark them in
            # the checkpoint so a later mtime change does not re-queue them.
            try:
                head = path.read_text(errors='ignore')[:4000]
                meta = _index_frontmatter(head)
                if score_multiplier({"path": rel, **meta}) == 0.0:
                    checkpoint[rel] = st.st_mtime
                    continue
            except OSError:
                pass
            files.append(VAULT / rel)

    return files

# ── Indexing ────────────────────────────────────────────────────────────

def build_index():
    INDEX_DIR.mkdir(exist_ok=True)
    
    # Load checkpoint
    checkpoint = {}
    if CHECK_FILE.exists():
        with open(CHECK_FILE) as f:
            checkpoint = json.load(f)
    
    # Load existing index
    docs = []
    if INDEX_FILE.exists():
        with open(INDEX_FILE, 'rb') as f:
            docs = pickle.load(f)
    
    # Drop anything that no longer exists on disk OR has moved into an
    # excluded directory. Only files being re-indexed had their old chunks
    # pruned (below), so a deleted or renamed note kept its chunks in the
    # index forever and went on surfacing in search results. The same thing
    # happened to files that were indexed before a directory was added to
    # EXCLUDE_DIRS — they kept their chunks even though get_files() would
    # never touch them again. Pruning by both checks (exists + not excluded)
    # catches both cases. Derived from the checkpoint + a fresh walk so it
    # can't disagree with get_files() about which paths are in scope.
    # Guard: if the vault root is missing (volume not mounted, path changed)
    # every path would look deleted and the whole index would be wiped.
    # Prune nothing.
    vault_fs = Path("/Users/admin/Documents/Obsidian Vault")
    if not vault_fs.is_dir():
        print(f"⚠️  Vault not found at {VAULT} — skipping prune to avoid wiping the index")
        removed = []
    else:
        # FS exception: existence checks for the derived-index prune are
        # read-only metadata; thousands of MCP exists() calls made the scan
        # take minutes. MCP stays the write path for vault notes.
        removed = [
            rel for rel in checkpoint
            if not (vault_fs / rel).exists()
            or _is_excluded(Path(rel).parts)
        ]
    if removed:
        gone = set(removed)
        docs = [d for d in docs if d['path'] not in gone]
        for rel in removed:
            del checkpoint[rel]
        print(f"🗑️  Dropped {len(removed)} deleted file(s) from the index", flush=True)

    # Get files to index
    files = get_files(checkpoint)
    batch_cap = int(os.environ.get("VAULT_INDEX_BATCH", "0") or 0)
    if batch_cap > 0:
        files = files[:batch_cap]
    if not files:
        if removed:
            # Still persist the pruning — returning early here would silently
            # discard it and leave the deleted files' chunks on disk.
            with open(INDEX_FILE, 'wb') as f:
                pickle.dump(docs, f)
            with open(CHECK_FILE, 'w') as f:
                json.dump(checkpoint, f)
            print(f"✅ Indexed 0 files, {len(docs)} total chunks")
            return
        print("✅ Index is up to date")
        return

    print(f"📚 Indexing {len(files)} new/changed files...", flush=True)

    def _save():
        # Atomic replace: a killed writer must never leave a truncated pickle.
        tmp_idx = INDEX_FILE.with_name(INDEX_FILE.name + ".tmp")
        tmp_cp = CHECK_FILE.with_name(CHECK_FILE.name + ".tmp")
        with open(tmp_idx, 'wb') as out:
            pickle.dump(docs, out)
        with open(tmp_cp, 'w') as out:
            json.dump(checkpoint, out)
        os.replace(tmp_idx, INDEX_FILE)
        os.replace(tmp_cp, CHECK_FILE)

    model = load_model()
    indexed = 0
    total_chunks = 0
    
    vault_fs = Path("/Users/admin/Documents/Obsidian Vault")

    def _mtime(rel, f):
        local = vault_fs / rel
        if local.is_file():
            return local.stat().st_mtime
        return f.stat().st_mtime

    for f in files:
        rel = str(f.relative_to(VAULT))
        local = vault_fs / rel

        try:
            # FS exception: the Obsidian MCP bridge on 127.0.0.1:27124 can be
            # down while the local vault mount is fine. Indexing is read-only,
            # so read from disk and keep MCP as the write path for notes.
            text = (local.read_text(errors='ignore') if local.is_file()
                    else f.read_text(errors='ignore'))
            # Carry parsed frontmatter metadata (T09) so ranking can exclude
            # unprocessed/archived raw notes without reading markdown at query
            # time. Keys are always present (empty when absent) so every new
            # entry has a uniform shape; old pickle entries omit them and are
            # handled by score_multiplier via .get() (backward compatible).
            fm_meta = _index_frontmatter(text)
            clean_text = clean(text)
            
            if not clean_text:
                checkpoint[rel] = _mtime(rel, f)
                continue
            
            chunks = sentence_chunks(clean_text)
            if not chunks:
                checkpoint[rel] = _mtime(rel, f)
                continue
            
            # Remove old chunks for this file
            docs = [d for d in docs if d['path'] != rel]
            
            # Encode and add new chunks
            embeddings = model.encode(chunks, show_progress_bar=False, batch_size=32)
            
            for chunk_text, emb in zip(chunks, embeddings):
                docs.append({
                    'path': rel,
                    'text': chunk_text[:250],
                    'emb': emb.astype(np.float32),
                    'keywords': extract_keywords(chunk_text),  # For hybrid search
                    **fm_meta,  # parsed type/status/domain for policy ranking
                })
                total_chunks += 1
            
            checkpoint[rel] = _mtime(rel, f)
            indexed += 1
            
            if indexed % 50 == 0:
                _save()
                print(f"  {indexed} files, {total_chunks} chunks...", flush=True)
        
        except Exception as e:
            print(f"  ⚠️ {rel}: {e}", flush=True)
            try:
                checkpoint[rel] = _mtime(rel, f)
            except OSError:
                pass
    
    _save()
    print(f"✅ Indexed {indexed} files, {len(docs)} total chunks", flush=True)

def search(query, top_k=5, threshold=0.20, hybrid_weight=0.3):
    """Search with hybrid semantic + keyword scoring."""
    if not INDEX_FILE.exists():
        return []
    
    model = load_model()
    
    with open(INDEX_FILE, 'rb') as f:
        docs = pickle.load(f)
    
    # Semantic encoding
    q_emb = model.encode(query, show_progress_bar=False)
    
    # Keyword extraction for hybrid boost
    query_keywords = set(extract_keywords(query))
    
    results = []
    for d in docs:
        # Retrieval policy (T09/T13): exclude down-ranked raw notes and apply
        # tier boosts / bulk-stream down-weight to the base score. score=0.0
        # means "exclude", so it never enters results.
        mult = score_multiplier(d)
        if mult <= 0.0:
            continue
        # Semantic score
        sem_sim = float(np.dot(q_emb, d['emb']) / (np.linalg.norm(q_emb) * np.linalg.norm(d['emb'])))
        
        # Keyword score (BM25-like)
        kw_score = 0.0
        if 'keywords' in d and query_keywords:
            chunk_kw = set(d['keywords'])
            if chunk_kw:
                overlap = len(query_keywords & chunk_kw)
                kw_score = overlap / max(len(query_keywords), len(chunk_kw))
        
        # Combined score, scaled by the retrieval-policy multiplier
        combined = ((1 - hybrid_weight) * sem_sim + hybrid_weight * kw_score) * mult
        
        if combined >= threshold:
            results.append((combined, sem_sim, kw_score, d))
    
    results.sort(key=lambda x: x[0], reverse=True)
    
    # Deduplicate by file
    seen = set()
    unique = []
    for combined, sem_sim, kw_score, d in results:
        if d['path'] not in seen:
            seen.add(d['path'])
            unique.append({
                'score': combined,
                'semantic_score': sem_sim,
                'keyword_score': kw_score,
                **d
            })
        if len(unique) >= top_k:
            break
    
    return unique

def get_context(query, top_k=3):
    """Get formatted context for LLM integration."""
    results = search(query, top_k=top_k)
    if not results:
        return ""
    
    lines = ["### Relevant Vault Documents\n"]
    for i, r in enumerate(results, 1):
        lines.append(f"**{i}.** [{r['score']*100:.0f}%] `{r['path']}`")
        lines.append(f"> {r['text'][:200]}...")
        lines.append("")
    
    return '\n'.join(lines)

# ── CLI ─────────────────────────────────────────────────────────────────

def main():
    if len(sys.argv) < 2:
        print("Usage: python3 vault_search_auto.py index|search|context")
        sys.exit(1)
    
    cmd = sys.argv[1]
    
    if cmd == "index":
        build_index()
    elif cmd == "search" and len(sys.argv) >= 3:
        results = search(' '.join(sys.argv[2:]))
        for i, r in enumerate(results, 1):
            print(f"\n{i}. [{r['score']*100:.0f}%] {r['path']}")
            print(f"   {r['text'][:150]}...")
    elif cmd == "context" and len(sys.argv) >= 3:
        print(get_context(' '.join(sys.argv[2:])))
    else:
        print("Usage: python3 vault_search_auto.py index")
        print("       python3 vault_search_auto.py search 'query'")
        print("       python3 vault_search_auto.py context 'query'")

if __name__ == "__main__":
    main()
