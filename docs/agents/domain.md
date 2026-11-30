# Domain Docs

Single-context repository:

- **`GLOSSARY.md`** at the repo root defines canonical domain terminology (`Conversation`, `Codex Thread`, `Neutral Brief`, `Backstage Cross-Check`, `Roundtable Ledger`, `Resolution Brief`).
- **`docs/adr/`** stores Architecture Decision Records that must be respected across changes.

When naming concepts in code, skills, docs, or tests, use `GLOSSARY.md` terms and flag any conflict with `docs/adr/` explicitly rather than overriding silently.
