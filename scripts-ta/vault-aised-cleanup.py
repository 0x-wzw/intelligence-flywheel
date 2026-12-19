#!/usr/bin/env python3
"""
vault-aised-cleanup.py — deterministic, idempotent AISED vault maintenance.

Operates ONLY on:
  <vault>/Inbox/Notion/     (the Notion sync landing zone)
  <vault>/Work/AISED/       (the filed AISED corpus)
  <vault>/*.md              (top-level root notes)

Never touches .obsidian, .hermes, .trash, or any other folder.

Pipeline (all gated behind --apply; default is dry-run):
  1. Intra-folder dedupe of Inbox/Notion  — drop byte-identical slug/Title twins,
     keep the more readable variant.
  2. Tag AISED docs                        — add `project: aised` to inbox/root notes
     whose frontmatter title matches the AISED keyword set and lack a project key.
  3. Cross-folder dedupe                    — delete inbox copies byte-identical to a
     file already in Work/AISED (re-synced duplicate of an already-filed doc).
  4. Move tagged docs into Work/AISED       — on basename collision: identical -> delete
     source; different bytes -> leave + emit ANOMALY (a genuine Notion edit to review).

Prints a human summary (or JSON with --json) and appends an audit line to
~/.hermes/logs/aised-cleanup.log.
"""
import argparse
import datetime
import hashlib
import json
import os
import re
import sys

from vault_mcp import VAULT_ROOT
from vault_mcp_path import VaultPath, client

DEFAULT_VAULT_STR = "/Users/admin/Documents/Obsidian Vault"
DEFAULT_VAULT = VaultPath(DEFAULT_VAULT_STR)
AUDIT_LOG = os.path.expanduser("~/.hermes/logs/aised-cleanup.log")

AISED_TITLE_RE = re.compile(
    r"title:.*(AISED|AiSED|DAULAT|MAHKAMAH|LAKSAMANA|TUAH|RIMBA|PENDETA|PERWIRA|Istana.?Pitch)",
    re.IGNORECASE,
)


def md5(path):
    # FS exception: hashlib needs raw file bytes; the Obsidian MCP bridge
    # exposes text content only, so binary equivalence checks stay on disk.
    h = hashlib.md5()
    with open(VAULT_ROOT / str(path), "rb") as fh:
        h.update(fh.read())
    return h.hexdigest()


def readability_score(name):
    """Higher = more human-readable variant to keep among byte-identical twins."""
    body = name[:-3] if name.endswith(".md") else name
    s = 0
    if "—" in body:            # em dash — Title-Case Notion export
        s += 1000
    s += body.count("-") * 10       # more word separation
    if any(c.isupper() for c in body):
        s += 5
    return (s, -len(name))          # tie-break: shorter name


def frontmatter_block(text):
    """Return (fm_text, full_match) for the leading --- ... --- block, or (None, None)."""
    m = re.match(r"---\n(.*?\n)---\n", text, re.S)
    if not m:
        return None, None
    return m.group(1), m.group(0)


def list_md(directory: VaultPath, recursive=False):
    out = []
    if not directory.is_dir():
        return out
    if recursive:
        out.extend(p for p in directory.rglob("*.md") if p.is_file())
    else:
        out.extend(p for p in directory.iterdir()
                   if p.name.endswith(".md") and p.is_file())
    return out


def run(vault: VaultPath, apply):
    inbox = vault / "Inbox" / "Notion"
    aised = vault / "Work" / "AISED"
    aised.mkdir(parents=True, exist_ok=True)

    report = {"deduped": [], "tagged": [], "moved": [], "anomalies": []}

    # ---- 1. Intra-folder dedupe of Inbox/Notion -------------------------------
    groups = {}
    for p in list_md(inbox):
        groups.setdefault(md5(p), []).append(p)
    for _h, paths in groups.items():
        if len(paths) < 2:
            continue
        keep = sorted(paths, key=lambda p: readability_score(p.name), reverse=True)[0]
        for p in paths:
            if p == keep:
                continue
            report["deduped"].append(p.name)
            if apply:
                client().delete(str(p))

    # ---- 2. Tag AISED docs (inbox + top-level root) ---------------------------
    for p in list_md(inbox) + list_md(vault):
        try:
            text = p.read_text(encoding="utf-8")
        except Exception:
            continue
        fm, full = frontmatter_block(text)
        if fm is None or not AISED_TITLE_RE.search(fm):
            continue
        if re.search(r"^project:", fm, re.M):
            continue
        new_fm = re.sub(r"(title:.*\n)", r"\1project: aised\n", fm, count=1)
        if new_fm == fm:                       # no title line — prepend
            new_fm = "project: aised\n" + fm
        report["tagged"].append(p.name)
        if apply:
            p.write_text(text.replace(full, "---\n" + new_fm + "---\n", 1))

    # ---- 3. Cross-folder dedupe (inbox byte-identical to a filed AISED doc) ---
    aised_hashes = {md5(p) for p in list_md(aised)}
    for p in list_md(inbox):
        if md5(p) in aised_hashes:
            report["deduped"].append(p.name + " (==Work/AISED)")
            if apply:
                client().delete(str(p))

    # ---- 4. Move project:aised docs into Work/AISED ---------------------------
    for p in list_md(inbox) + list_md(vault):
        try:
            head = p.read_text(encoding="utf-8")[:400]
        except Exception:
            continue
        if not re.search(r"^project: aised", head, re.M):
            continue
        base = p.name
        target = aised / base
        if target.exists():
            if md5(p) == md5(target):
                report["deduped"].append(base + " (dup of filed)")
                if apply:
                    client().delete(str(p))
            else:
                report["anomalies"].append(
                    "COLLISION: %s differs from Work/AISED copy — left in place for review" % base
                )
            continue
        report["moved"].append(base)
        if apply:
            client().move(str(p), str(target))

    return report


def summarize(report):
    lines = [
        "AISED cleanup summary:",
        "  deduped: %d" % len(report["deduped"]),
        "  tagged:  %d" % len(report["tagged"]),
        "  moved:   %d" % len(report["moved"]),
        "  anomalies: %d" % len(report["anomalies"]),
    ]
    for a in report["anomalies"]:
        lines.append("  ! " + a)
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description="Deterministic AISED vault cleanup.")
    ap.add_argument("--vault-path", default=DEFAULT_VAULT_STR)
    ap.add_argument("--apply", action="store_true", help="perform changes (default: dry-run)")
    ap.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    args = ap.parse_args()

    vault = VaultPath(args.vault_path)
    if not vault.is_dir():
        sys.exit("vault not found: %s" % args.vault_path)

    report = run(vault, args.apply)
    report["mode"] = "apply" if args.apply else "dry-run"
    report["counts"] = {k: len(report[k]) for k in ("deduped", "tagged", "moved", "anomalies")}

    # audit log (best-effort)
    try:
        os.makedirs(os.path.dirname(AUDIT_LOG), exist_ok=True)
        stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with open(AUDIT_LOG, "a", encoding="utf-8") as fh:
            fh.write("%s [%s] deduped=%d tagged=%d moved=%d anomalies=%d\n" % (
                stamp, report["mode"], report["counts"]["deduped"],
                report["counts"]["tagged"], report["counts"]["moved"],
                report["counts"]["anomalies"]))
    except OSError:
        pass

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(summarize(report))


if __name__ == "__main__":
    main()
