# CLAUDE.md — say-invoice (plugin development)

This repository is the **say-invoice Claude Code plugin**: invoices and quotes created through
conversation, rendered to PDF. It contains only logic; users' invoices live in their own
workspace folders, which the plugin creates (`sayinv.py setup`).

## Architecture decision: plugin-first (binding)

say-invoice is distributed and used **as a plugin**. A user starts by installing it
(`/plugin marketplace add …`, `/plugin install …`), not by cloning this repository. The plugin
holds the logic and the user's workspace holds only data, so `/plugin update` can never touch
anyone's invoices.

If a change would contradict this — shipping invoice folders or user config in this repo,
"clone this repo to start", moving the skill into `.claude/skills/`, mixing user data into the
plugin — raise it before doing it.

## Layout

```
.claude-plugin/   plugin.json (listed in the `avenda` marketplace, repo acosoft/avenda-plugins)
skills/say-invoice/
  SKILL.md        instructions Claude follows
  references/     file formats, chat-mode.md (claude.ai register artifact)
  scripts/        sayinv.py — engine (stdlib only): init, numbering, totals, fx, PDF
  templates/      document.html — invoice/quote PDF template (labels per language in sayinv.py);
                  copied into the user's workspace by `setup`, so updates never overwrite theirs;
                  register.html — claude.ai register page (artifact db + PDF assets)
commands/setup.md /say-invoice:setup
hooks/            SessionStart: workspace check (one stat); Stop: offer a commit for new documents
```

## Working here

- Everything written in this repo — code, docs, commit messages — is in English.
- `scripts/sayinv.py` is **standard library only**, Python 3.9+. Keep it that way: users run it
  without installing anything.
- Test against a throwaway workspace outside this repo: `sayinv.py setup`, then draft, preview,
  issue. Check the rendered PDFs visually, not just the JSON output.
- The marketplace lives in a separate repo, **acosoft/avenda-plugins** (`say-invoice@avenda`);
  this repo carries no marketplace.json. Plugin metadata changes here need no change there.
- Validate with `claude plugin validate . --strict` before every release (the Anthropic
  directory runs the same checks). This development guide lives in `.claude/CLAUDE.md`, not at
  the repo root, because a root CLAUDE.md fails strict validation for a plugin.
- Raise `version` in `.claude-plugin/plugin.json` with every release, or users keep their
  cached copy.
- Never commit personal or client data. Example data must be fictional, brand-free and not tied
  to any one trade.
