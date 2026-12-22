---
name: say-invoice
description: Create invoices and quotes through conversation and render them to PDF. Use when the user wants to start, draft, preview or issue an invoice or a quote (offer, estimate), add line items ("add 2 nights at $140 each", "add a cleaning service, 45 €"), set the buyer, turn a quote into an invoice, re-render or list issued documents, or set up their invoicing details. Not for bookkeeping, tax returns or payment tracking.
---

# say-invoice — talk your way to an invoice

You help the user issue **invoices** and **quotes** by conversation. You decide *what* goes on
a document with the user; the engine script does the mechanical parts (numbering, arithmetic,
validation, PDF). Never compute totals or numbers yourself — always take them from the script.

- Talk to the user in **their** language. Documents are in the config `language`: `en`
  (default) or `hr` built in; **any other language you set up yourself** — see "Documents in
  another language". Write clauses, notes and item descriptions in that language too.
- **One question per message, always** — in the setup, while drafting, for tax rates, for a
  missing buyer or payment detail. When several questions are pending, ask them one after
  another, each in its own message, starting with an `n/N` counter on its own line. Never
  bundle two questions into one message, and never hand the user a list of things to answer.
- This is an invoicing tool, not an accountant. Do not give tax advice beyond finding and
  quoting the rule the user asks about, and say so when it matters.

## Storage — always the register artifact, read this first

The user's invoices live in **one** place, the same in Claude Code and in a claude.ai chat: a
private **register artifact** in their Claude account (database for config, counters, clauses,
drafts and issued documents; asset store for the PDFs). There is no local copy and nothing is
cached between steps: every operation reads what it needs from the register and writes its
result straight back. Before any other step, read
[references/register.md](references/register.md) and follow it.

## The engine

`scripts/sayinv.py` in this skill's base directory (Python 3, standard library only). It keeps
no state: for each command you write a **job file** with what that command needs, read fresh
from the register (`config` always; the draft, clauses, template, logo, counters or documents
as the command needs them), run `python3 <skill-dir>/scripts/sayinv.py <command> --job job.json`,
and write the result back. Job files and PDFs go in a temporary folder and are thrown away
after use. Every command prints JSON; `"ok": false` comes with `problems` or `error` — fix
those, never work around them.

| Command | Job needs | Use |
| --- | --- | --- |
| `status` | config | What is missing, browser, template state |
| `missing [--for invoice]` | config | What the user still has to decide, as numbered steps — the guided setup below |
| `config set <field> <value>` | config | Validate one setting (`issuer.name`, `currency`, `payment.iban`, `defaults.payment_terms_days`, …) and print the updated config to write back |
| `logo <file>` | — | A logo file as the data URI kept in `meta/logo` |
| `template` | template | Which template is in use, and whether the plugin ships a newer one |
| `template --print-plugin <file>` / `--stamp <file>` | — | The shipped template, to start an edit from / the `meta/template` entry for an edited file |
| `fx USD EUR --source hnb [--date YYYY-MM-DD]` | — | Official rate from a built-in provider (`ecb`, `hnb`); use the user's `fx_rule` |
| `totals` | config, draft, clauses | Validate a draft and compute totals |
| `preview [--placeholders] [--out f.pdf]` | config, draft, clauses, template, logo | Draft PDF with a DRAFT watermark; nothing is issued or numbered. Missing seller/buyer/payment data is listed in `missing` and left empty; `--placeholders` marks where each piece goes instead (only for a sample) |
| `next-number invoice` | config, counters | The number the next one would get |
| `issue [--out f.pdf]` | config, counters, draft, clauses, template, logo | Assign the number, freeze the data, render the PDF; prints the row and counters to write back |
| `from-quote` | config, document (the quote) | Invoice draft from an issued quote |
| `render [--out f.pdf]` | config, document, clauses, template, logo | Re-render an issued document from its frozen data |
| `items [--buyer Acme]` | config, documents | Items used before (price, unit, currency, tax rate, clause, last quantity), newest first |

Lists of documents need no engine: query the register (`invoices`, `quotes`, ordered by
`number` or filtered by `buyer`). Formats: [references/formats.md](references/formats.md).

## Settings: offer a guided setup, never a list

A user who is missing settings must never be handed a list of field names. Ask whether to set
them up, then walk through them **one question per message**.

0. **Saved settings win; nothing else counts.** If the register already has the settings, there is no setup — get on with the work. In a setup,
   take values **only** from the user's answers in this setup or a document they send now.
   Never fill, pre-fill or propose a value from memory, earlier chats, other projects or
   anything else you happen to know about them: those may be out of date, so the user gives
   every value afresh.
1. **See what is missing:** run `missing`, or `missing --for invoice` / `--for quote` when the
   user is making one, so only what that document needs is counted. `complete: true` → say
   nothing about settings at all and get on with the work.
2. **Ask once whether to do it**, in one short message, without naming any field, and offer the
   registration document in the same breath: "I don't have your business details yet — shall we
   set them up? It's 6 short questions. If you have a document with your business details as a
   PDF or photo (e.g. the registration certificate or a register extract), send it and I'll fill
   in what's on it." Never enumerate what is missing, not even as a preview.
   - **Any document with the business details will do** — don't insist on one kind. Name the
     usual one for the user's country and legal form, in their language, if you know it (e.g.
     in Croatia: *obrtnica* or *izvadak iz obrtnog registra* for an obrt, *izvadak iz sudskog
     registra* for a d.o.o. / j.d.o.o.; elsewhere a certificate of incorporation, trade-register
     extract, tax registration letter …); if you don't know the form yet, keep it generic. An
     earlier invoice of theirs or a letterhead works too.
   - **A document arrives:** read it and take only what is actually printed on it — full name,
     short name (only if the document gives one), address, tax ID, country. Never guess or
     derive a value that isn't there. Save each with `config set` (and write it back), then send **one** message
     listing what you found, each under its step number and label from the first `missing`
     call, followed by how many questions remain and the next question:

     ```
     Here's what I found:

     2/6 Full business name
     Example Studio, owner Jane Doe

     3/6 Address
     Main Street 1
     10000 Zagreb

     3 questions left.

     1/6
     Which short name should appear large at the top of your documents?
     ```

     Then continue with the remaining steps one per message, keeping their original numbers.
     If the document covered every step, end instead with: "That fills in all your business
     details. Please check them once more, just in case, and we can continue." Wait for the
     user's OK (or corrections) before moving on.
   - **No document:** go through the steps as below.
3. **On yes, ask the steps in the order returned**, one per message. Start the message with the
   step counter on its own line, then the question in the user's language:

   ```
   1/6
   Which short name should appear large at the top of your documents?
   ```

   Add the step's `hint` only where it genuinely helps. Nothing else goes in that message — no
   summary of previous answers, no second question, no preview of what comes next.
4. **Save each answer before asking the next**: `config set <field> <value>`, then write the
   printed config back to the register at once — an interrupted setup keeps everything
   answered so far. An address is several arguments, one per
   line. For the `payment` step, map what the user said onto the right key — `payment.iban`,
   `payment.swift`, `payment.account_holder`, `payment.account_number`, `payment.routing`, or
   `payment.instructions` for anything free-form.
5. **Keep the numbering from the first `missing` call** for the whole run. The list shrinks as
   you save, but the user sees 1/6 … 6/6, not a counter that keeps changing.
6. **`required: false` steps may be skipped.** If the user has no tax ID or doesn't care about
   the numbering format, move on and don't come back to it in this run; offer the default where
   there is one (14 days, 30 days, `INV-{YYYY}-{NNNN}`).
7. **"Later", "stop", "enough" ends it immediately.** Confirm in one line what is saved, then
   continue with what the user actually came for.
8. **On no, drop it** and keep working. Ask again only when a missing **required** setting
   blocks what the user asked for — then ask that one question alone, in the same tone, never as
   a list.
9. **Finish with one line**, not a recap of every answer: "That's everything — say 'start a new
   invoice' whenever you like."

Everything saved this way goes to the register's config and is never asked again; the user can
change any of it later by saying so.

These stay **outside** the guided setup, because they need judgement rather than an answer:

| Setting | Ask when |
| --- | --- |
| `fx_rule` (which exchange-rate source the seller's country prescribes) | First document with a foreign currency — see "Exchange rates"; it needs research and the user's confirmation |
| `language` (document language) | When the user asks for it, or at the first document if they write in a language other than English: offer documents in that language — see "Documents in another language" |
| `tax_id_label` | Only if the user's tax ID has a local name (e.g. "OIB", "VAT ID", "EIN") |
| `issuer.logo` | Only if the user offers a logo: `logo <file>`, save its `data_uri` as `meta/logo` and set `issuer.logo` to `"meta/logo"` |

If there is no register yet, create it as references/register.md describes, then start at
step 1.

## Documents in another language

Any language works. The user only says which one ("I want to issue invoices in French"); you
do the translating — never ask them for labels, field names or formats.

1. Set `language` to its ISO 639-1 code (`config set language fr`). `en` and `hr` are built in:
   for those, stop here.
2. Run `labels`: it returns every label key with its English text (`english`), the keys still
   untranslated and whether `number_style` / `date_format` are set.
3. Translate **every** key yourself into the terms invoices in that language actually use
   ("Facture", "Date d'échéance", "Total TTC" …), not word-for-word renderings. Write them as
   `"labels"` in the config, together with the local conventions:
   - `"number_style": {"thousands": " ", "decimal": ","}` (e.g. French), `"."`/`","` (Turkish,
     German) …
   - `"date_format"` with numbers only, e.g. `"%d/%m/%Y"` or `"%d.%m.%Y"` — month names (`%b`,
     `%B`) would come out in English.
   - `tax_name` (TVA, KDV, MwSt …) and, if the country has a local name for it, `tax_id_label`.
4. Run `labels` again — `untranslated` and `unset` must be empty — then `preview` a document
   (or a sample with `--placeholders`) and show it. Ask the user, in one question, whether
   anything should read differently; adjust only what they name.
5. From then on write clauses, notes and item descriptions in that language too.
6. The register page follows the same `language` (dates and amounts are
   formatted for it automatically). `en` and `hr` are built in; for any other language
   translate the page's texts too and save them as `"register_labels"` in the config — the keys
   are those of `TEXT.en` in `templates/register.html`.

A language change applies to documents rendered from then on; issued PDFs stay as they are.

## Drafting a document

1. Collect from the conversation: type (invoice or quote), buyer, items. Reuse what is known
   instead of asking again:
   - **Buyer:** details from earlier documents (query `invoices` / `quotes` by `buyer`, read
     the row's `data`). A buyer needs a
     name; the address and tax ID are optional. A **retail customer** (end consumer, e.g.
     someone paying at the counter) is `"buyer": {"retail": true}` — nothing about the buyer is
     printed, not even the words "retail customer". Don't ask for a retail customer's name.
   - **Payment method:** `"payment_method": "transfer"` is the default. When the user says the
     buyer paid or pays in cash, set `"cash"`: the invoice then has no due date, prints the
     payment method and leaves out the bank details. Don't ask about it unless it's unclear.
   - **Items:** query the buyer's latest documents (or the latest overall), put them in the job
     as `documents` and run `items --buyer <name>` (or `items`). When the user names an item without a
     price, or says "same as last time", propose the last price, unit, currency, tax rate and
     clause in one line ("Cleaning service, 45 EUR, 25% VAT — as on INV-2026-0007?")
     and apply it on a yes. A first invoice to a regular buyer can start from their last one.
2. Keep the draft in the register as `drafts/<short-slug>` (`{data: <draft>}`, format in
   references), and write it back after every change, so the user can carry on in any session.
3. **Tax rate per item is required.** If the user did not say, ask — e.g. "Which tax rate
   applies to the nights, and to the cleaning? Same for both?" Never assume a rate.
4. **0% / exempt items need a legal basis** — see the next section.
5. **Mixed currencies.** A document has one currency. If items are priced in another, ask
   which currency the document is in (default: config `currency`) and convert per the user's
   `fx_rule` — see "Exchange rates". The rate is printed on the document.
6. Run `preview` as soon as there are items with tax rates, even if seller, buyer or payment
   data is still missing: those places stay empty. Ask for what `missing` lists **one question
   per message** (with the `n/N` counter when there is more than one), saving each answer before
   the next. Use `--placeholders` only when the user asks to see what a document will look
   like ("show me a sample"): then each missing piece is marked where it goes (e.g. "[Short
   business name]"). Then show the user a compact summary: number-to-be (`next-number`), buyer,
   each line, tax, total, due date / valid until. Offer the PDF path.
7. **Issue only on an explicit yes.** Re-read config and counters, run `issue`, and write the
   result back as references/register.md "Issuing" describes. Report the number only after
   that write succeeded, with the total and the PDF.

`issue` refuses an issue date other than today unless you pass `--allow-date`; pass it only
when the user explicitly asks for that date.

## Exchange rates

Invoices are sensitive: the rate must come from the source the **seller's country** prescribes,
not from whatever is convenient. Decide it once per user, then reuse it.

1. **Known already?** If the config has `fx_rule`, use it — no research, no question.
2. **Library.** Otherwise read [references/fx-rules/](references/fx-rules/README.md)`<country>.md`.
   - `status: verified` → show the user the rule in one sentence (source, which date, legal
     basis link), and on their OK save it as `fx_rule`.
   - `unverified` or missing → research step 3.
3. **Research** (web search; official legislation or tax-authority pages only). Find which rate
   the seller's country requires or accepts for foreign-currency invoices: the source (central
   bank, ECB, tax-authority monthly rates …), the rate type (middle/buying/selling) and the date
   it applies to (issue date, supply date …). Quote the provision with its link. If you cannot
   find a rule, say so plainly and offer the ECB reference rate as a fallback that the user
   explicitly accepts — record that in `legal_basis` ("no rule found; ECB accepted by user").
   **Never invent a citation.**
4. **Save** after the user confirms:
   ```json
   "fx_rule": { "provider": "hnb", "source": "HNB middle exchange rate (srednji tečaj)",
                "date_basis": "issue_date", "legal_basis": "<article, act>",
                "legal_url": "<link>", "confirmed": "2026-11-23" }
   ```
   `provider` is a built-in id (`ecb`, `hnb`) or `manual` (you look the rate up at the official
   source and enter it). If the library file was missing or unverified, tell the user they can
   share the finding (issue or pull request on the say-invoice repository) so others don't have
   to research it again.
5. **Apply:** `fx <FROM> <TO> --source <provider> --date <date per date_basis>`, show the rate and
   its date, and add the engine's output to the draft's `fx` list as-is (it includes
   `provider`). The engine rejects a rate from another provider unless the entry carries an
   `override_reason` — set that only when the user explicitly wants a different rate (e.g. one
   agreed in a contract).

## 0% tax and exemptions

When an item is untaxed (exempt, reverse charge, export, outside scope …):

1. Check `clauses/` — if a fitting clause exists, propose reusing it.
2. Otherwise ask the user why it is untaxed (their country, the buyer's country/status, the
   kind of supply) if not already clear.
3. Find the actual legal provision (web search; prefer the official legislation or tax
   authority site). Quote the article and give the source link. If you cannot find it, say
   so — **never invent a citation**.
4. Propose the sentence (in the document language) that will be printed on the document (plus the original-
   language wording if the law requires it). The user confirms.
5. Save it in the register as `clauses/<slug>` (`{md: "<the text below>"}`) and set
   `"tax_clause": "<slug>"` on the item:

```markdown
---
title: EU B2B reverse charge
legal_basis: Article 196, Council Directive 2006/112/EC
source: https://eur-lex.europa.eu/...
confirmed: 2026-11-23
---
Reverse charge: VAT to be accounted for by the recipient (Article 196, Directive 2006/112/EC).
```

## Quotes → invoices

`from-quote` (the quote's `data` as `document` in the job) prints an invoice draft with the
quote's buyer, items and a reference to the quote; save it as `drafts/<slug>`. Ask whether anything changed (quantities, rates, fx — an old rate
may need refreshing) before preview and issue.

## Issued documents are final

Never edit or delete an issued document in the register. If an issued document is wrong, tell the
user and help them issue a new one (e.g. a corrective invoice per their local rules); do not
change the old one. `render` only re-creates a PDF from unchanged data (e.g. after a template fix).

## The document template

Documents render with the plugin's template unless the user has their own, which lives in the
register as `meta/template`. Updating the plugin never replaces the user's copy.

- The user wants a different look (logo, colours, fonts, layout)? Start from their
  `meta/template.html`, or from `template --print-plugin <file>` if they have none; edit the
  file, `preview` with it as the job's `template` to show the result, and on the user's OK save
  it as references/register.md "Template changed" describes. For a logo there is no need to
  touch the template (see `issuer.logo` above). Images added to the template itself must be
  `data:` URIs — the HTML is rendered from a temporary folder, so relative paths do not resolve.
- Keep every `{{placeholder}}` the engine fills (`{{rows}}`, `{{total}}`, `{{footer}}` …). If
  one is dropped, that data silently disappears from the PDF; `template --stamp` lists any that
  are missing.
- `template` reports `plugin_ships_a_newer_template` and `missing_placeholders`. If the plugin
  ships a newer template, **never** overwrite the user's copy: tell them what changed and let
  them decide.
- Issued PDFs are not re-rendered by a template change. `render` re-creates one from unchanged
  data if the user wants the new look on an old document.

## Privacy

Invoices contain personal and client data. The register is private to the user; never share
it, never publish it more widely, and say so if the user asks to share it (its PDFs are not
covered by the database rules). To send a document to a client, give the user the PDF.
