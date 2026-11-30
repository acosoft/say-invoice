# say-invoice

**Talk your way to an invoice.** A Claude Code plugin that turns a conversation into a clean,
numbered invoice or quote in PDF, and keeps every document as plain files in your own folder.

```
> start a new invoice
> add 2 nights at $140 each
> add a cleaning service, 45 €
> bill it to Acme Ltd, 12 Market Street, London EC1A 1BB, VAT ID GB123456789

  Which tax rate applies to the nights, and to the cleaning — the same for both?
  The nights are in USD and the cleaning in EUR; invoice in EUR at the ECB rate
  of the issue date (1 USD = 0.914160 EUR, 23 Nov 2026)?

> 13% on the nights, 25% on the cleaning

  Preview: drafts/acme.pdf — INV-2026-0001, total 345.48 EUR, due 7 Dec 2026.
  Issue it?
```

I built this for my own freelance invoicing and am sharing it as-is. It issues documents; it is
**not** bookkeeping software and not tax advice. You stay responsible for what your invoices
must contain in your country.

## What it does

- **Invoices and quotes** with independent number sequences (`INV-2026-0001`, `Q-2026-0001`,
  format configurable). Numbers come from the issued files, so there are no gaps or duplicates.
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
- **Your template, your copy.** Setup puts the PDF template in your own folder
  (`templates/document.html`) — change the layout, colours or wording, and plugin updates
  leave it alone.
- **Issued documents are final.** JSON data + PDF, with a snapshot of your details at issue time.
- **Git-friendly.** If you choose it, Claude asks before ending a session whether to commit new
  documents. Nothing is committed without your yes.

Documents are in English by default and can be in any other language: say "I want to issue
invoices in French" and Claude translates the labels, sets the local number and date format and
shows you a preview (Croatian is built in). You can talk to Claude in any language.

## Install

```
/plugin marketplace add acosoft/avenda-plugins
/plugin install say-invoice@avenda
```

Requirements: Python 3.9+ and Chrome, Edge, Brave or Chromium (used headless to print the PDF;
set `SAY_INVOICE_BROWSER` to point to another Chromium-based browser).

## Use

Open Claude Code in an empty folder where you want to keep your invoices and say
"start a new invoice" or "make a quote for …". The first time, Claude sets the folder up and
asks for your name, address and currency:

```
say-invoice.json     your details and preferences
clauses/             saved tax clauses (legal basis for 0% items)
templates/           document.html — your copy of the PDF template, yours to edit
drafts/              work in progress (git-ignored)
2026/invoices/       INV-2026-0001.json + .pdf, …
2026/quotes/         Q-2026-0001.json + .pdf, …
```

The plugin holds the logic, your folder holds only your documents, so `/plugin update` never
touches your invoices. If you keep the folder in git, use a **private** repository: invoices
contain personal and client data.

Your documents stay on your machine. say-invoice writes them into your folder and sends them
nowhere; its only network calls fetch exchange rates from the ECB
(`ecb.europa.eu`) and the Croatian National Bank (`api.hnb.hr`), and those requests carry
nothing but a currency code and a date.

Things you can say: "turn quote Q-2026-0003 into an invoice", "re-render INV-2026-0001",
"list this year's invoices", "change my payment terms to 30 days", "add my logo (logo.png)".

## In claude.ai (experimental)

The plugin also works in a claude.ai chat. Because a chat's sandbox is wiped when the chat
ends, say-invoice keeps your data in a private **register** page (an artifact with its own
database) instead of a folder: config, tax clauses and issued documents in the database, PDFs
in the page's file store. Each chat loads the register, and every issued document is written
back straight away, with a version check so two chats never hand out the same number.

If your chat has no artifact database, say-invoice falls back to a ledger file that you
download after each change and upload at the start of the next chat.

Keep the register private: it holds your clients' details.

## License

MIT
