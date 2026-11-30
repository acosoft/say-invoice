# Chat mode (claude.ai) — the register artifact

In a claude.ai chat, the sandbox is wiped when the chat ends, so the workspace folder cannot be
the record. Instead the user's data lives in a private **register artifact**: a published page
whose artifact database holds the config, clauses and issued documents, and whose asset store
holds the PDFs. Each chat **hydrates** a throwaway workspace from the register, works on it with
the engine as usual, and **writes back** each change.

This mode is experimental. If a step fails in a way this file does not cover, tell the user
plainly what failed and fall back to the ledger file (last section). Never pretend a write
succeeded.

## Tools

Use the Artifact tool. Its database calls appear either as `Artifact` actions `read_db` /
`write_db` (with `db_op`: get, list, query, set, update, delete, batch) or as a separate
`ArtifactData` tool whose `action` is that op — use whichever this chat has. Check
`Artifact action: "capabilities"` (if offered) for `db` and `assets`. No `db` → ledger fallback.

## Database layout

| Path | Content |
| --- | --- |
| `meta/config` | `{schema: "say-invoice/1", registerId, rev, config: <say-invoice.json>}` |
| `meta/template` | the user's own document template, if they have one — `{sha256, updated, plugin_version, html, asset: {id, url}}` (absent → the plugin's template) |
| `clauses/<id>` | `{md: "<clauses/<id>.md file text>"}` |
| `invoices/<number>` | `{number, issue_date, buyer: "<name>" (null for a retail customer), total, currency, data: <issued JSON>, pdf: {id, url}}` |
| `quotes/<number>` | same shape as invoices |

`data` is the engine's frozen JSON, byte-for-byte what `issue` wrote. The top-level fields are
copies for the page's list. `pdf` is added after the asset upload.

## Finding or creating the register

1. `Artifact action: "list"` and look for a page titled "Invoice register". For each candidate,
   read `meta/config` and accept it only if `schema` is `"say-invoice/1"`. Several valid ones →
   ask the user which one.
2. None → tell the user you will create a private register page that keeps their invoices
   between chats, and on their OK publish `templates/register.html` (this skill's directory,
   `${CLAUDE_SKILL_DIR}` or `/mnt/skills/plugins/say-invoice/`) with:
   ```json
   "capabilities": {
     "db": {"rules": [
       {"path": "meta",     "read": "owner", "write": "owner"},
       {"path": "clauses",  "read": "owner", "write": "owner"},
       {"path": "invoices", "read": "owner", "write": "owner"},
       {"path": "quotes",   "read": "owner", "write": "owner"}
     ]},
     "assets": {},
     "downloads": true
   }
   ```
   Then `set` `meta/config` to `{schema: "say-invoice/1", registerId: "<random 12 chars>",
   rev: 0, config: {"issuer": {"name": "", "address": []}, "currency": "", "payment": {}}}`.
   The page's language follows `config.language` (`en`, `hr` built in; other languages read
   `config.register_labels` — see SKILL.md "Documents in another language").
3. **Template updated?** When the plugin's `templates/register.html` differs from the published
   page, republish it to the same `url` with the full `capabilities` above (the database and
   assets are kept). Tell the user in one line; this is a page update, not a data change.
4. Never share the register: assets are not covered by the db rules, and it holds client data.
   Say so once when it is created.

## Hydrate (start of every chat, before the first engine command)

1. `get` `meta/config`; remember its **version** (for compare-and-set) and `rev`.
2. `list` `clauses`, `invoices`, `quotes` (follow pagination).
3. Write a bundle file and import it into a fresh folder:
   ```json
   {"schema": "say-invoice/1", "config": <meta.config>,
    "template": "<meta.template.html>",
    "clauses": {"<id>": "<md>", ...},
    "invoices": {"<number>": <data>, ...}, "quotes": {"<number>": <data>, ...}}
   ```
   `template` only when `meta/template` exists — see "The user's own template" below. `import`
   writes it to `templates/document.html`, and every document of this chat renders with it.
   `mkdir -p /tmp/say-invoice && cd /tmp/say-invoice && python3 <skill-dir>/scripts/sayinv.py import bundle.json`
4. From here on, follow SKILL.md as in a normal workspace. PDFs of old documents are not
   local: `render <number>` re-creates one, or link the stored asset.
5. Check `template` in the `import` output: `in_use: "plugin"` means this chat renders with the
   template shipped in the plugin, `source: "bundle"` means the user's own came from the
   register.

## Writing back

Write back right after every change — the chat can end at any moment.

- **Config changed** (any edit of `say-invoice.json`, including **every single answer** in the
  guided setup): `update` `meta/config` with the full new `config` and `rev + 1`, with
  `if_version` = the version you hold. Keep the new version. Do it right after each `config
  set`, not at the end of the setup and not only when a document is issued — the register is
  the only place the settings survive, and a chat that ends mid-setup must not lose them. The
  page shows the config live, so "Business details" fills in as you go; if it still says
  nothing is saved after an answer, the write-back did not happen.
- **Clause saved:** `set` `clauses/<id>` to `{md}`.
- **Document issued:** run `issue` with `--keep-draft`. Then one atomic `batch`:
  1. `update` `meta/config` → `{rev: rev + 1}` with `if_version` = the version you hold;
  2. `set` `invoices/<number>` (or `quotes/…`) to the row with `data` = the issued JSON file.

  On `version_mismatch`, another chat changed the register: do **not** report the number. Delete
  the local issued JSON and PDF, hydrate again into a new folder, and re-run `issue` on the kept
  draft — it may get a different number. Tell the user only the final number.
  After the batch succeeds, delete the draft, then upload the PDF to the register's asset store
  (`Artifact` publish with `url` = the register, `file_path` = the PDF, `asset: true`) and
  `update` the row with `pdf: {id, url}`. A failed upload does not undo the issue; say so and
  retry later.
- **Template changed** (the user asked for a different look and you edited
  `templates/document.html`): upload the file to the register's asset store (`Artifact` publish
  with `url` = the register, `file_path` = the template, `asset: true`), then `set`
  `meta/template` to `{sha256, updated: "<today>", plugin_version, html: "<file text>",
  asset: {id, url}}`. No `rev` bump — it is layout, not document data.
- **Give the user the PDF:** the register page offers Open (shows the PDF on the page) and
  Download buttons per document (links
  to `/_blob/` do not open inside the artifact frame). Also copy it to the chat's download folder if the environment has one
  (e.g. `/mnt/user-data/outputs/`) and mention the register link.

Drafts are not stored in the register. If the user may continue a draft in another chat, offer
to save it as `drafts/<slug>` in the db (same `set`), and delete it when issued.

## The user's own template

A template edited in the sandbox would die with the chat, so it lives in the register: as an
**asset** (the file itself, which the register page can offer for download, same as the PDFs)
and inline in `meta/template.html`, because hydrating must not depend on fetching a blob.

- `sha256` (of the file text) decides what is current. Hydrate from `html`, and if its hash does
  not match `sha256`, treat the entry as broken: render with the plugin's template and say so —
  never guess which copy is right.
- Only for a template over 100 KiB (the 256 KiB document limit): store `asset` alone, no `html`,
  and hydrate by fetching `asset.url`. If that fetch fails, fall back to the plugin's template
  and tell the user their layout could not be loaded in this chat; do **not** issue documents
  with a layout the user did not ask for without saying it.
- Changing the template never touches issued documents. Offer `render <number>` if the user
  wants an old document in the new layout, and re-upload that PDF asset afterwards.

## PDF rendering

The engine finds the sandbox's Playwright `chrome-headless-shell` by itself (full Chromium can
hang without a display). Do not ask the user which browser to use or present alternatives; if
rendering still fails, set `SAY_INVOICE_BROWSER` to the headless shell's path and retry.

## Platform limits

Measured in a chat on 2026-11-23; check them again if a write starts failing:

- One database document holds up to 256 KiB, a database up to 25k documents, an artifact up to
  20 MB in total, and one asset up to 20 MiB.
- A `batch` is atomic up to 50 writes and supports `if_version` (compare-and-set). The page's own
  JS database has no compare-and-set, which is why only Claude allocates numbers.
- A top-level document is not allowed, so the config lives at `meta/config`.
- `list` has no title filter — find the right register by the marker in `meta/config`.
- There is no change history. Add a `log` collection if one is ever needed.
- Assets are **not** covered by the database rules, so a shared register leaks its PDFs.
- Decide what a chat can do from `Artifact action: "capabilities"` (`db`, `assets`), never from
  the user's plan.

## Git, hooks

There is no git and no Stop hook in chat. Skip the Git section of SKILL.md entirely.

## Ledger fallback (when the chat has no artifact database)

1. Hydrate from a ledger file the user uploads (`say-invoice-ledger.json`), or start empty with
   `setup` if they have none.
2. The ledger carries the template too (`export` puts it in the bundle, `import` installs it),
   so a custom layout survives there as well, without any asset store.
3. After every change run `export --out say-invoice-ledger.json`, give the user that file
   together with the PDF, and tell them clearly: **upload this file at the start of the next
   chat**, otherwise numbering restarts. Numbering is only as safe as the latest ledger they
   keep.
