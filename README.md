# say-invoice

**Talk your way to an invoice.** A Claude plugin that turns a conversation into a clean,
numbered invoice or quote in PDF, and keeps every document in a private register in your Claude
account — the same one in Claude Code and on claude.ai.

```
> start a new invoice
> add 2 nights at $140 each
> add a cleaning service, 45 €
> bill it to Acme Ltd, 12 Market Street, London EC1A 1BB, VAT ID GB123456789

  Which tax rate applies to the nights, and to the cleaning — the same for both?
  The nights are in USD and the cleaning in EUR; invoice in EUR at the ECB rate
  of the issue date (1 USD = 0.914160 EUR, 23 Nov 2026)?

> 13% on the nights, 25% on the cleaning

  Preview: acme.pdf — INV-2026-0001, total 345.48 EUR, due 7 Dec 2026.
  Issue it?
```

I built this for my own freelance invoicing and am sharing it as-is. It issues documents; it is
**not** bookkeeping software and not tax advice. You stay responsible for what your invoices
must contain in your country.

## What it does

- **Invoices and quotes** with independent number sequences (`INV-2026-0001`, `Q-2026-0001`,
  format configurable). The counter moves together with each new document in one version-checked
  write, so there are no gaps or duplicates, even across sessions.
- **Asks only what it needs, when it needs it — one question at a time.** Your name and
  address to start (or send a document with your business details, e.g. a register extract, and it fills in what's on it);
  bank details at your first invoice; numbering format just before you issue.
- **Business and retail buyers, transfer or cash.** A retail customer leaves the buyer block
  empty; a cash invoice has no due date and no bank details.
- **Tax rates per line**, always asked, never assumed. For 0% / exempt items Claude looks up the
  legal basis, shows you the source, and saves the confirmed wording as a reusable clause.
- **Mixed currencies** on one document, converted at the official rate your country's rules
  prescribe (researched once and remembered; ECB reference rate as fallback), with the rate
  printed on the document.
- **Remembers your items.** "Same as last time" reuses the price, unit and tax rate from your
  earlier documents.
- **Draft first.** Preview any time; anything still missing is simply left empty and listed
  back to you, or marked in place when you ask to see a sample.
- **Quote → invoice** in one step.
- **Your template, your copy.** Ask for a different layout, colours or wording and your own
  copy of the PDF template is kept in your register; plugin updates leave it alone.
- **Issued documents are final.** JSON data + PDF, with a snapshot of your details at issue time.
- **One register, everywhere.** Start an invoice in Claude Code, find it on claude.ai the next
  day. The register page lists your documents with Open and Download buttons.

Documents are in English by default and can be in any other language: say "I want to issue
invoices in French" and Claude translates the labels, sets the local number and date format and
shows you a preview (Croatian is built in). You can talk to Claude in any language.

## Install

```
/plugin marketplace add acosoft/avenda-plugins
/plugin install say-invoice@avenda
```

In claude.ai, add it from Customize > Plugins.

Requirements: a Claude account with artifacts. In Claude Code also Python 3.9+ and Chrome, Edge,
Brave or Chromium (used headless to print the PDF; set `SAY_INVOICE_BROWSER` to point to another
Chromium-based browser).

## Use

Say "start a new invoice" or "make a quote for …". The first time, Claude creates your
**register** — a private page in your Claude account — and asks for your name, address and
currency, one question at a time.

The register holds everything that must last: your details and preferences, saved tax clauses,
your template, every issued document and its PDF. There is no local copy to go stale: Claude
reads what it needs from the register for each step and writes every change back straight
away, with a version check so two sessions never hand out the same number. A draft started in
Claude Code can be finished on claude.ai, and the other way round. The plugin holds only the logic, so updating it never touches your invoices.

Things you can say: "turn quote Q-2026-0003 into an invoice", "re-render INV-2026-0001",
"list this year's invoices", "change my payment terms to 30 days", "add my logo (logo.png)".

## Privacy

Your invoices are stored in your own Claude account, in a page only you can open. **Keep it
private**: it holds your clients' details, and its PDFs are not protected by the page's
database rules if you share it. say-invoice sends your documents nowhere else; its only other
network calls fetch exchange rates from the ECB (`ecb.europa.eu`) and the Croatian National
Bank (`api.hnb.hr`), and those requests carry nothing but a currency code and a date.

If the artifact database is not available, say-invoice can fall back to a ledger file that you
keep and provide at the start of each session.

## License

MIT
