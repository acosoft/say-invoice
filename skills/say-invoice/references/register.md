# Storage — the register artifact

say-invoice keeps the user's data in one place, wherever it runs: a private **register
artifact** in the user's Claude account. It is a published page whose artifact database holds
the config, numbering counters, clauses, drafts, the user's own template and logo, and the
issued documents, and whose asset store holds the PDFs. Claude Code and a claude.ai chat read
and write the same register in the same way, so a document started in one can be finished in
the other, and the numbering is shared.

There is **no local copy**. Nothing is hydrated, cached or synced: each operation reads what it
needs from the register at that moment, runs the engine on a throwaway job file, and writes the
result straight back. A value you read several messages ago may be stale — read it again.

If a step fails in a way this file does not cover, tell the user plainly what failed. Never
pretend a write succeeded.

## Tools

The same operations go by different names in the two environments. Use whichever this session
has.

| Operation | claude.ai chat (`Artifact` tool) | Claude Code (artifacts MCP server) |
| --- | --- | --- |
| What this user can use | `Artifact action:"capabilities"` | `describe_capabilities` |
| Find the register | `Artifact action:"list"` | `list_artifacts` (`query: "Invoice register"`) |
| Create / update the page | `Artifact` publish with `capabilities` | `publish_version` (or `publish_files`), then `declare_capabilities` |
| Read one document | `read_db` / `ArtifactData` `get` | `db_get` |
| List or query a collection | `read_db` / `ArtifactData` `list`, `query` | `db_list`, `db_query` (follow `nextCursor`) |
| Write (atomic batch, compare-and-set) | `write_db` `batch` with `if_version` | `db_write` `ops` with `ifVersion` |
| Upload a PDF / template file | `Artifact` publish with `asset: true` | `upload_asset` |
| Read an uploaded file back | fetch the asset url | `read_asset` |

Notes on the Claude Code tools:

- `db_write` needs `ifVersion` on **every** op that touches an existing document (a `delete`
  too); only a new document goes without. The versions come from `db_get`, `db_list`,
  `db_query` and earlier `db_write` results.
- One `db_write` at a time; after a call of many ops, wait 2 seconds before the next.
- A new page is published first and declared after: `publish_version` (title
  "Invoice register", icon `invoice`) → `read_declaration` → `declare_capabilities` with the
  declaration below and the version `read_declaration` returned.

No artifact tools at all (Claude Code not signed in to a claude.ai account, or the artifacts
connector turned off)? Tell the user that say-invoice keeps invoices in their Claude account
and needs it, and how to enable it in this environment if you know; issue nothing until it
works. Only if the user explicitly prefers it, use the ledger fallback (last section).

## Job files

The engine is stateless: every command that needs data takes `--job <file>`, a JSON object you
write from fresh register reads (format at the top of `scripts/sayinv.py` and in formats.md).
Put job files and PDFs in a temporary folder — `/tmp/say-invoice` in a chat,
`"${TMPDIR:-/tmp}/say-invoice"` in Claude Code, never the user's project — and treat them as
gone after the command: never take a value from an old job file.

The engine lives in this skill's directory (`${CLAUDE_SKILL_DIR}`; in a chat also
`/mnt/skills/plugins/say-invoice/`).

## Database layout

| Path | Content |
| --- | --- |
| `meta/config` | `{schema: "say-invoice/1", registerId, rev, counters: {invoice: {"2026": 7}, quote: {…}}, config: <config>}` |
| `meta/template` | the user's own document template, if they have one — `{html, sha256, updated, plugin_version, plugin_template_sha256, asset: {id, url}}` (absent → the plugin's template) |
| `meta/logo` | `{data_uri}`, if the user has a logo (`issuer.logo` is then `"meta/logo"`) |
| `clauses/<id>` | `{md: "<clause text with frontmatter>"}` |
| `drafts/<slug>` | `{data: <draft>, updated}` — work in progress, deleted when issued |
| `invoices/<number>` | `{number, issue_date, buyer: "<name>" (null for a retail customer), total, currency, data: <issued document>, pdf: {id, url}}` |
| `quotes/<number>` | same shape as invoices |

`data` is the engine's frozen document, exactly as `issue` printed it. The top-level fields are
copies for the page's list and for queries. `pdf` is added after the asset upload.

`counters` holds the last sequence number per document type: per year (`"2026"`) when the
numbering pattern restarts yearly, otherwise under `"all"`. It moves only together with a new
document, in one atomic compare-and-set write — that is what keeps numbers gap-free and unique
across sessions.

## Finding or creating the register

1. List the user's artifacts and look for a page titled "Invoice register". For each candidate,
   read `meta/config` and accept it only if `schema` is `"say-invoice/1"`. Several valid ones →
   ask the user which one. Keep its slug/url for the session (the slug is not data, it does
   not go stale).
2. None → tell the user you will create a private page in their Claude account that keeps
   their invoices, and on their OK publish `templates/register.html` (this skill's directory)
   with this declaration:
   ```json
   {
     "db": {"rules": [
       {"path": "meta",     "read": "owner", "write": "owner"},
       {"path": "clauses",  "read": "owner", "write": "owner"},
       {"path": "drafts",   "read": "owner", "write": "owner"},
       {"path": "invoices", "read": "owner", "write": "owner"},
       {"path": "quotes",   "read": "owner", "write": "owner"}
     ]},
     "assets": {},
     "downloads": true
   }
   ```
   Then create `meta/config` as `{schema: "say-invoice/1", registerId: "<random 12 chars>",
   rev: 0, counters: {invoice: {}, quote: {}},
   config: {"issuer": {"name": "", "address": []}, "currency": "", "payment": {}}}`.
   The page's language follows `config.language` (`en`, `hr` built in; other languages read
   `config.register_labels` — see SKILL.md "Documents in another language").
3. **Page outdated?** When the plugin's `templates/register.html` differs from the published
   page, republish it to the same artifact, keeping the declaration above (the database and
   assets are kept). Tell the user in one line; this is a page update, not a data change.
4. Never share the register: assets are not covered by the db rules, and it holds client data.
   Say so once when it is created, and give the user its link.

## Older registers (no `counters`)

A register created before 0.9.0 has no `counters` in `meta/config`. Before its first issue,
list the numbers already issued of that type (follow pagination) and pass them once in the job
as `"numbers"`: `issue` seeds the counter from the highest one and prints `counters`, which the
issuing write stores. From then on the counter is used and nothing is listed. Add the
`drafts` rule to the page's declaration at the same time.

## Reading (before every operation)

Read only what the command needs, right before running it:

- **Always:** `meta/config` — its `config`, `counters`, `rev` and the document **version** (for
  compare-and-set). Put the whole document in the job as `config`; the engine unwraps it.
- **Draft:** `drafts/<slug>` → the job's `draft`.
- **Clauses:** `clauses/<id>` for each `tax_clause` the items use → `clauses: {id: md}`.
- **Template / logo:** `meta/template` → `template`, and `meta/logo` → `logo`, only when they
  exist and the command renders.
- **Earlier documents** (buyer details, "same as last time"): query `invoices` / `quotes` by
  `buyer`, newest first, a handful at most → `documents`.

## Writing back

Write back right after every change — the session can end at any moment.

- **Config changed** (any `config set`, including **every single answer** in the guided setup):
  update `meta/config` with the printed `config` and `rev + 1`, compare-and-set on the version
  you just read. Do it right after each answer, not at the end of the setup. The page shows the
  config live, so "Business details" fills in as you go; if it still says nothing is saved after
  an answer, the write-back did not happen.
- **Clause saved:** set `clauses/<id>` to `{md}`.
- **Draft changed:** set `drafts/<slug>` to `{data, updated}` (with its version, if it exists).
- **Logo:** set `meta/logo` to `{data_uri}` from `logo <file>`, and `issuer.logo` to
  `"meta/logo"` in the config (config write above).
- **Template changed:** run `template --stamp <file>`, upload the file as an asset, then set
  `meta/template` to the printed `meta_template` plus `html` (the file text) and `asset`. No
  `rev` bump — it is layout, not document data.

## Issuing

1. Read `meta/config` (version, counters), the draft, its clauses and, if any, template and logo.
2. Run `issue`. It prints `number`, `pdf`, `counters`, `row_path` and `row`.
3. One atomic write:
   - update `meta/config` with `{counters: <printed counters>, rev: rev + 1}`, compare-and-set
     on the version from step 1;
   - set `<row_path>` to `row` (a new document, so no version: if it already exists the write
     is refused, which also guards against a duplicate number);
   - delete `drafts/<slug>` (with its version).
4. On a version conflict, another session issued or changed the config in between: the number
   is **not** real. Discard the PDF, go back to step 1 and issue again — it may get a different
   number. Tell the user only the final number.
5. After the write succeeds, upload the PDF as an asset and update the row with
   `pdf: {id, url}`. A failed upload does not undo the issue; say so, and retry with `render`.
6. Give the user the PDF: the register page has Open and Download buttons per document. In
   Claude Code, also offer to copy the PDF wherever they want it; in a chat, copy it to the
   download folder if there is one (e.g. `/mnt/user-data/outputs/`). Mention the register link.

## The user's own template

It lives in the register as `meta/template.html` (read for every render, so no blob fetch is
needed) and as an **asset** (the file itself, which the page can offer for download).

- `sha256` (of the HTML text) decides what is current; the engine refuses a template whose text
  does not match it. Then render with the plugin's template (leave `template` out of the job)
  and say so — never guess which copy is right.
- Only for a template over 100 KiB (the 256 KiB document limit): store `asset` alone, no `html`,
  and read the asset into the job. If that fails, say the user's layout could not be loaded;
  do **not** issue documents with a layout the user did not ask for without saying it.
- Changing the template never touches issued documents. Offer `render` if the user wants an
  old document in the new layout, and re-upload that PDF asset afterwards.

## PDF rendering

- **Claude Code:** the engine uses the user's Chrome, Edge, Brave or Chromium, headless. If none
  is found, say so; the user can set `SAY_INVOICE_BROWSER` to another Chromium-based browser.
- **claude.ai chat:** the engine finds the sandbox's Playwright `chrome-headless-shell` by itself
  (full Chromium can hang without a display). Do not ask the user which browser to use; if
  rendering still fails, set `SAY_INVOICE_BROWSER` to the headless shell's path and retry.

## Platform limits

Measured on 2026-11-23; check them again if a write starts failing:

- One database document holds up to 256 KiB, a database up to 25k documents, an artifact up to
  20 MB in total, and one asset up to 20 MiB.
- A write batch is atomic up to 50 ops and supports compare-and-set. The page's own JS database
  has no compare-and-set, which is why only Claude allocates numbers.
- A top-level document is not allowed, so the config lives at `meta/config`.
- Listing artifacts by title is not reliable — find the right register by the marker in
  `meta/config`.
- There is no change history. Add a `log` collection if one is ever needed.
- Assets are **not** covered by the database rules, so a shared register leaks its PDFs.
- Decide what a session can do from the capability check, never from the user's plan.

## Ledger fallback (only when the artifact database is unavailable)

The ledger is the register in one file, `say-invoice-ledger.json`:
`{schema: "say-invoice/1", meta: {config, template, logo}, clauses: {}, drafts: {}, invoices: {}, quotes: {}}`,
each entry shaped like the database document of the same path. Work exactly as above, reading
from and writing to that file instead of the database. After every change give the user the
file together with the PDF and tell them clearly: **keep this file and provide it at the start
of the next session**, otherwise numbering restarts. When the register becomes available, offer
to move the ledger into it, document by document.
