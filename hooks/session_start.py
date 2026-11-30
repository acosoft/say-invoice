#!/usr/bin/env python3
"""SessionStart hook: one cheap check — is this folder a say-invoice workspace?

- Workspace found (say-invoice.json here or in a parent): silent, nothing added.
- No workspace, folder empty: tell Claude to offer setup in its first reply.
- No workspace, folder has other content (likely an unrelated project, since the plugin is
  installed for every folder): add a one-line hint only, so Claude offers setup if the user
  brings up invoices — never nag in unrelated projects.
"""

import json
import sys
from pathlib import Path


def main() -> None:
    try:
        event = json.load(sys.stdin)
    except Exception:
        event = {}
    cwd = Path(event.get("cwd") or ".").resolve()
    if any((p / "say-invoice.json").is_file() for p in [cwd, *cwd.parents]):
        return
    try:
        empty = not any(not e.name.startswith(".") for e in cwd.iterdir())
    except OSError:
        return
    if empty:
        ctx = ("say-invoice: this folder is empty and not yet an invoicing workspace. In your "
               "first reply, briefly offer to set it up for invoices and quotes "
               "(/say-invoice:setup). Ask once; if the user declines or wants something else, "
               "drop it.")
    else:
        ctx = ("say-invoice: this folder is not an invoicing workspace. Do not mention it unless "
               "the user asks about invoices or quotes; then offer /say-invoice:setup in a "
               "dedicated folder.")
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart",
                                             "additionalContext": ctx}}))


if __name__ == "__main__":
    main()
