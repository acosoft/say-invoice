# Formats

All data is JSON (UTF-8) and lives in the register artifact — see [register.md](register.md)
for where each piece is stored. Amounts are decimal strings or numbers; prices are **net**
(before tax). Dates are `YYYY-MM-DD`.

## Job file (input to every engine command)

```json
{
  "config":    { "schema": "say-invoice/1", "rev": 4, "counters": {}, "config": {} },
  "counters":  { "invoice": { "2026": 7 } },
  "clauses":   { "eu-reverse-charge": "---\ntitle: ...\n---\nReverse charge: ..." },
  "template":  { "html": "<!DOCTYPE html>...", "sha256": "..." },
  "logo":      "data:image/png;base64,...",
  "draft":     { },
  "document":  { },
  "documents": [ { } ],
  "numbers":   [ "INV-2026-0001" ]
}
```

`config` is the `meta/config` document as read (or just its inner `config`); `counters` is
taken from it when not given separately. Only what the command needs has to be there (table in
SKILL.md). `numbers` only seeds the counters of a register that predates them.

## Config (`meta/config.config`)

```json
{
  "issuer": {
    "name": "Example Studio, owner Jane Doe",
    "short_name": "Example Studio",
    "address": ["Main Street 1", "10000 Zagreb", "Croatia"],
    "tax_id": "12345678901",
    "email": "hello@example.com",
    "phone": "+385 1 000 0000",
    "website": "example.com",
    "extra": {"Wisetag": "@examplestudio"},
    "logo": "meta/logo"
  },
  "language": "en",
  "tax_id_label": "OIB",
  "tax_name": "VAT",
  "country": "HR",
  "currency": "EUR",
  "fx_rule": {
    "provider": "hnb",
    "source": "HNB middle exchange rate (srednji tečaj)",
    "date_basis": "issue_date",
    "legal_basis": "<article, act>",
    "legal_url": "<link>",
    "confirmed": "2026-11-23"
  },
  "payment": {
    "account_holder": "Example Studio",
    "bank": "Example Bank",
    "iban": "HR00 0000 0000 0000 0000 0",
    "swift": "EXAMHR2X",
    "instructions": "Optional free text, e.g. for non-IBAN payments."
  },
  "defaults": { "payment_terms_days": 14, "quote_valid_days": 30 },
  "numbering": { "invoice": "INV-{YYYY}-{NNNN}", "quote": "Q-{YYYY}-{NNNN}" },
  "date_format": "%d %b %Y",
  "footer": "Optional line printed at the bottom of every document."
}
```

`language` (optional, default `en`): document language. Built in: `en`, `hr` (labels, number
and date format). Any other language: Claude translates the labels and saves them as
`"labels": {"invoice": "Facture", ...}` — `labels` lists every key with its English text and
which are still untranslated (those fall back to English). `number_style`
(`{"thousands": " ", "decimal": ","}`) and `date_format` (strftime; use numbers only, month
names come out in English) set the local conventions; both also override a built-in language.

`issuer.short_name` (optional) is the trading name printed large in the header; the full
legal `name` is always printed in the footer with the address and tax ID.

Only `issuer.name`, `issuer.address` and `currency` are needed to start; `payment` before the
first invoice; `country` and `fx_rule` when
first needed. Other `payment` keys the template prints: `account_number`, `routing`.

**Numbering tokens:** `{YYYY}` / `{YY}` year of the issue date, `{N…}` the sequence, zero-padded
to the number of `N`s. With a year token the sequence restarts every year; without one it never
restarts. Invoices and quotes have independent sequences. The last number used is kept in
`meta/config.counters` and moves only together with the new document, in one compare-and-set
write (references/register.md "Issuing").

### Writing the config

`config set <field> <value>` validates one value and prints the whole updated config, which you
write back to `meta/config`: `issuer.*` (not `logo`), `country`, `currency`, `language`,
`tax_id_label`, `tax_name`, `footer`, `date_format`, `defaults.payment_terms_days`,
`defaults.quote_valid_days`, `numbering.invoice`, `numbering.quote` and `payment.<account_holder|bank|iban|swift|
account_number|routing|instructions>`. An address takes one argument per line. Everything else
(`fx_rule`, `labels`, `issuer.extra`) you change in the config object directly before writing
it back. A logo goes through `logo <file>` into `meta/logo`.

`missing [--for invoice|quote]` lists what is still empty as numbered steps, each with the
question to ask; `SETUP_STEPS` in `scripts/sayinv.py` holds that order and wording.

## Draft (`drafts/<slug>.data`)

```json
{
  "type": "invoice",
  "currency": "EUR",
  "issue_date": "2026-11-23",
  "supply_date": "2026-11-20",
  "due_date": "2026-12-07",
  "buyer": {
    "name": "Acme Ltd",
    "address": ["12 Market Street", "London EC1A 1BB", "United Kingdom"],
    "tax_id": "GB123456789",
    "tax_id_label": "VAT ID",
    "email": "billing@acme.example"
  },
  "items": [
    { "description": "Accommodation", "details": "20-22 November",
      "quantity": 2, "unit": "nights", "unit_price": 140, "currency": "USD", "tax_rate": 13 },
    { "description": "Cleaning service", "quantity": 1,
      "unit_price": 45, "tax_rate": 25 }
  ],
  "fx": [
    { "from": "USD", "to": "EUR", "rate": "0.902446", "date": "2026-11-13",
      "source": "HNB middle exchange rate (srednji tečaj)", "provider": "hnb" }
  ],
  "notes": "Thank you for your business.",
  "reference": "PO 4711",
  "fields": {"Booking": "BK-2041", "Customer account": "ACC-1042"}
}
```

- `type`: `invoice` (default) or `quote`. Quotes use `valid_until` instead of `due_date`.
- `buyer`: only `name` is required; `address`, `tax_id` and the rest are optional. A retail
  customer (end consumer) is `{"retail": true}`: the buyer block stays empty and nothing about
  the buyer is required or printed.
- `payment_method`: `transfer` (default) or `cash`. A cash invoice has no `due_date` (setting
  one is an error), prints the payment method under the dates and omits the bank details; it
  does not need `payment` in the config.
- Defaults filled at preview/issue: `issue_date` = today, `currency` = config,
  `due_date` / `valid_until` from `defaults`.
- Item `currency` defaults to the document currency; any other currency needs an `fx` entry
  (`from` = item currency, `to` = document currency), taken from the engine's `fx` output. It
  must come from the config's `fx_rule.provider` unless it has an `override_reason`.
- `tax_rate` is a percentage (0–100) and is **required** on every item; `0` requires
  `tax_clause` naming a clause in the register (`clauses/<id>`), e.g.
  `"tax_rate": 0, "tax_clause": "eu-reverse-charge"`.
- `fields` (optional): extra label/value pairs printed under the dates, in order. Only what the
  user asks for; nothing is added by default.
- `notes` and `payment.instructions` are free text; `{number}` is replaced by the document number.
- Never put `number` in a draft — `issue` assigns it.

## Issued document (`invoices/<number>.data`)

The draft plus: `number`, `issued_at` (timestamp), `status: "issued"`, `seller` (a snapshot of
`issuer` + `payment` at issue time, so later config changes never alter old documents) and
`totals` (per-line amounts, tax per rate, net, tax total, total). Treat it as read-only.

## Clause (`clauses/<id>.md`)

```markdown
---
title: EU B2B reverse charge
legal_basis: Article 196, Council Directive 2006/112/EC
source: https://eur-lex.europa.eu/...
confirmed: 2026-11-23
---
Reverse charge: VAT to be accounted for by the recipient (Article 196, Directive 2006/112/EC).
```

The text after the frontmatter is printed on the document.

## Document template (`meta/template.html`)

The plugin's `templates/document.html` unless the user has their own. `{{name}}` markers are
filled by the engine — `logo`, `issuer_name`, `issuer_lines`, `buyer_lines`, `doc_title`,
`number`, `meta`, `rows`, `sums`, `total`, `notes`, `footer`, `watermark`, `title`, `lang` and
the column labels `l_description`, `l_qty`, `l_amount`. Removing a marker removes that data
from the PDF; unknown markers are left in the HTML as written.

`plugin_template_sha256` records which shipped template the user's copy was made from, so
`template` can tell when the plugin has since shipped a different one.

## Rounding

Each line is `quantity × unit_price`, rounded half-up to cents, then converted (if needed) and
rounded again. Tax is computed per rate on the sum of that rate's lines and rounded to cents.
