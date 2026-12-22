---
description: Set up your say-invoice register (where your invoices are kept) or check the existing one
---

Use the say-invoice skill to set up invoicing.

1. Follow the skill's references/register.md: look for the user's register artifact. If one
   exists, say so in one line (with its link) and go to step 3.
2. Otherwise explain in one short message that say-invoice keeps invoices in a private page in
   their Claude account, the same in Claude Code and on claude.ai, and on their OK create it.
   Give them its link and say once that it must stay private.
3. Run `missing`. If it comes back `complete: true`, say the register is ready and stop.
   Otherwise follow "Settings: offer a guided setup, never a list" in the skill: ask once
   whether to set the details up now, and in the same message offer to fill them from any
   document carrying the business details (PDF or photo — e.g. a registration certificate or
   register extract). If one arrives, save what is on it, show what was found under its step
   numbers and how many questions remain; then ask the rest one per message with the step
   counter, saving each answer with `config set` and writing it back to the register before
   the next.
4. Finish with a single line on what to do next, e.g. "say: start a new invoice". Anything the
   user skipped is asked again only when it blocks a document.
