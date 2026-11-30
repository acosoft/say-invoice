#!/usr/bin/env python3
"""Stop hook: if the workspace opted into git ("git": "ask") and issued documents are
uncommitted, ask Claude to offer a commit — once per distinct set of changes.

Silent (exit 0, no output) in every other case: not a say-invoice workspace, git not
chosen, not a repository, nothing to commit, or already asked about these changes.
"""

import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

BASE_TRACKED = ["clauses", "say-invoice.json", "templates"]


def tracked(root: Path) -> list[str]:
    """What counts as invoicing data: the config, clauses, the template, and every <YYYY>
    folder of issued documents. Drafts are scratch and stay out."""
    years = sorted(d.name for d in root.iterdir()
                   if d.is_dir() and re.fullmatch(r"\d{4}", d.name))
    return BASE_TRACKED + years


def git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)


def main() -> None:
    try:
        event = json.load(sys.stdin)
    except Exception:
        return
    if event.get("stop_hook_active"):
        return
    start = Path(event.get("cwd") or ".").resolve()
    root = next((p for p in [start, *start.parents] if (p / "say-invoice.json").is_file()), None)
    if root is None:
        return
    try:
        cfg = json.loads((root / "say-invoice.json").read_text(encoding="utf-8"))
    except Exception:
        return
    if cfg.get("git") != "ask":
        return
    gitdir = git(root, "rev-parse", "--absolute-git-dir")
    if gitdir.returncode != 0:
        return
    status = git(root, "status", "--porcelain", "--untracked-files=all", "--", *tracked(root))
    changes = status.stdout.strip()
    if status.returncode != 0 or not changes:
        return
    digest = hashlib.sha256(changes.encode()).hexdigest()
    marker = Path(gitdir.stdout.strip()) / "say-invoice-last-prompt"
    if marker.is_file() and marker.read_text().strip() == digest:
        return
    marker.write_text(digest)
    files = [line[3:] for line in changes.splitlines()][:20]
    print(json.dumps({
        "decision": "block",
        "reason": (
            "say-invoice: these invoicing files are not committed yet: "
            + ", ".join(files)
            + ". Ask the user once whether to commit them now, proposing a short message "
            "(e.g. 'Issue INV-2026-0004 to Acme Ltd'). Commit only on a clear yes; "
            "never push. If they decline, just finish."
        ),
    }))


if __name__ == "__main__":
    main()
