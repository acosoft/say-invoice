---
description: Set up the current folder as your say-invoice workspace (or check an existing one)
---

Use the say-invoice skill to set up invoicing in the current folder.

1. Run the engine's `status`. If a workspace already exists, say so in one line and go to
   step 4 — do not run `setup` again.
2. Otherwise confirm this folder is where the user's invoices should live. If it looks like an
   unrelated project or the home directory, suggest a dedicated folder instead and stop.
3. Run the engine's `setup` to create the workspace.
4. Run `missing`. If it comes back `complete: true`, say the workspace is ready and stop.
   Otherwise follow "Settings: offer a guided setup, never a list" in the skill: ask once
   whether to set the details up now, and in the same message offer to fill them from any
   document carrying the business details (PDF or photo — e.g. a registration certificate or
   register extract). If one arrives, save what is on it, show what was found under its step
   numbers and how many questions remain; then ask the rest one per message with the step
   counter, saving each answer with `config set` before the next.
5. Finish with a single line on what to do next, e.g. "say: start a new invoice". Anything the
   user skipped is asked again only when it blocks a document.
