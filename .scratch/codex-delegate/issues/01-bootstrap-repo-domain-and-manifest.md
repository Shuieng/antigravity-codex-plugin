# 01: Bootstrap plugin repository, domain glossary, ADRs, and manifest

**What to build:** Establish the foundational open-source plugin package metadata, MIT license, adaptive logo asset, six-term domain glossary (`Conversation`, `Codex Thread`, `Neutral Brief`, `Backstage Cross-Check`, `Roundtable Ledger`, `Resolution Brief`), two Architecture Decision Records (`0001` CLI companion over sync MCP; `0002` evidence-gated roundtable and fresh post-implementation review), and the ultra-thin always-on routing rule (at most three lines), verified by structural manifest/domain contract tests.

**Blocked by:** None (can start immediately).

**Status:** ready-for-agent

- [ ] `plugin.json` contains only documented Antigravity manifest fields (`name: "codex-delegate"`, `displayName`, `version`, `description`, `logo`, `author: "Shuieng Yuan"`, `homepage`, `repository`, `suggestedPrompts`).
- [ ] `LICENSE` uses MIT (`Copyright (c) 2026 Shuieng`), and `assets/logo.svg` provides a square, high-contrast SVG with ~10% margin on transparent background.
- [ ] `GLOSSARY.md` defines the six canonical domain terms (`Conversation`, `Codex Thread`, `Neutral Brief`, `Backstage Cross-Check`, `Roundtable Ledger`, `Resolution Brief`) with `_Avoid_` entries and zero implementation details.
- [ ] `docs/adr/` records ADR-0001 and ADR-0002 concisely.
- [ ] `rules/AGENTS.md` contains no YAML frontmatter and is strictly <= 3 non-empty lines steering Codex tasks to `codex-delegate` and `codex-roundtable`.
- [ ] Automated pytest checks validate manifest schema compliance, `rules/AGENTS.md` line budget, and domain document presence.
