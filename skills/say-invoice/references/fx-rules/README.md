# Exchange-rate rules by country

One file per seller country (`<ISO 3166-1 alpha-2>.md`, e.g. `HR.md`). Each says which rate
source a seller in that country uses when a document involves another currency, so Claude
does not have to research it again.

```markdown
---
country: HR
provider: hnb                # built-in provider id (ecb, hnb) or "manual"
source: HNB middle exchange rate (srednji tečaj)
source_url: https://www.hnb.hr/...
date_basis: issue_date       # which date's rate: issue_date | supply_date | ...
legal_basis: <article + act>
legal_url: <link to the official text>
status: verified | unverified
verified_on: YYYY-MM-DD
---
Short explanation in plain English, including any exceptions.
```

Only `status: verified` files (legal basis read in the official text, with a link) may be
applied without asking. `unverified` files are a starting point for research, never an answer.

New countries are added by the plugin maintainer after verification. Users who researched a
rule can propose it via an issue or pull request.
