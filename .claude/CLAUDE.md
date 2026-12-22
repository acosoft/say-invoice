# CLAUDE.md — say-invoice (plugin development)

This repository is the **say-invoice Claude Code plugin**: invoices and quotes created through
conversation, rendered to PDF. It contains only logic; users' invoices live in a private
**register artifact** in their Claude account — the same storage in Claude Code (artifacts MCP
tools) and in a claude.ai chat (`Artifact` tool). There is no local copy: the engine is
stateless, each command gets a job file built from fresh register reads, and every result is
written straight back.

## Architecture decision: plugin-first (binding)

say-invoice is distributed and used **as a plugin**. A user starts by installing it
(`/plugin marketplace add …`, `/plugin install …`), not by cloning this repository. The plugin
holds the logic and the user's register artifact holds only data, so `/plugin update` can never touch
anyone's invoices.

If a change would contradict this — shipping invoice folders or user config in this repo,
"clone this repo to start", moving the skill into `.claude/skills/`, mixing user data into the
plugin — raise it before doing it.

## Layout

```
.claude-plugin/   plugin.json (listed in the `avenda` marketplace, repo acosoft/avenda-plugins)
skills/say-invoice/
  SKILL.md        instructions Claude follows
  references/     file formats, register.md (storage: the register artifact, both environments)
  scripts/        sayinv.py — stateless engine (stdlib only): job file in, JSON (+ PDF) out;
                  numbering, totals, validation, fx, PDF
  templates/      document.html — invoice/quote PDF template (labels per language in sayinv.py);
                  the user's own copy lives in the register, so updates never overwrite theirs;
                  register.html — the register page (artifact db + PDF assets)
commands/setup.md /say-invoice:setup
```

No hooks: the plugin must pass the Anthropic directory's validation, and hooks do not run in
claude.ai anyway. Anything a hook used to do belongs in the skill.

## Working here

- Everything written in this repo — code, docs, commit messages — is in English.
- `scripts/sayinv.py` is **standard library only**, Python 3.9+. Keep it that way: users run it
  without installing anything.
- Test the engine with job files in a temp folder (config, draft, counters …), and the whole
  flow against a throwaway register artifact: setup, draft, preview, issue, write back. Check the rendered PDFs visually, not just the JSON output.
- The marketplace lives in a separate repo, **acosoft/avenda-plugins** (`say-invoice@avenda`);
  this repo carries no marketplace.json. Plugin metadata changes here need no change there.
- Validate with `claude plugin validate . --strict` before every release (the Anthropic
  directory runs the same checks). This development guide lives in `.claude/CLAUDE.md`, not at
  the repo root, because a root CLAUDE.md fails strict validation for a plugin.
- Raise `version` in `.claude-plugin/plugin.json` with every release, or users keep their
  cached copy.
- Never commit personal or client data. Example data must be fictional, brand-free and not tied
  to any one trade.
