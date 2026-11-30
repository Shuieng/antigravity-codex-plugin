# 04: Three-Bucket Roundtable Ledger, dedicated Conversation spawner, Resolution Brief, and refactored roundtable skill

**What to build:** Deliver the complete refactored `codex-roundtable` vertical slice: a zero-dependency Roundtable Controller CLI managing persistent Three-Bucket `Roundtable Ledger` state across compaction, `Codex Thread` token-watermark/topic-rotation advisories, deterministic `ConversationService` dedicated `Conversation` spawning with graceful copy-paste fallback, and `Resolution Brief` generation with parent `Conversation` return links—paired with the refactored `codex-roundtable` `SKILL.md`.

**Blocked by:** 01: Bootstrap plugin repository, domain glossary, ADRs, and manifest

**Status:** ready-for-agent

- [ ] Roundtable Controller CLI (`init`, `show`, `update`, `rotate-check`, `spawn`, `resolve`) persists per-roundtable JSON + readable Markdown `Roundtable Ledger` files under `~/.cache/codex-delegate/roundtables/<id>/` tracking `parent_conversation_id`, `conversation_id`, active `codex_thread_id`, cumulative input tokens, and the Three Buckets (Verified Facts, Falsifiable Technical Claims, Normative Trade-offs & Locked Decisions).
- [ ] `rotate-check` (and `update` metadata) flags when switching major topics or crossing the ~1,000,000 input-token threshold so the skill rotates to a `--fresh` `Codex Thread` seeded with the compact ledger summary.
- [ ] `spawn` formats a valid `ConversationService/CreateConversation` POST (`Connect-Protocol-Version: 1`, `x-antigravity-csrf-token`, inherited `ANTIGRAVITY_PROJECT_ID`, `prompt: [{"text": "..."}]`), writes a self-contained Handoff Brief, returns a clickable `conversation://<new-id>` link, and degrades gracefully to a ready-to-copy handoff prompt when host RPC env vars or endpoints are unavailable.
- [ ] `resolve` generates a structured `Resolution Brief` Markdown file on disk and, when `parent_conversation_id` is present, outputs a clickable `[...](conversation://<parent-id>)` return link plus a ready-to-paste execution command.
- [ ] `skills/codex-roundtable/SKILL.md` encodes bilingual triggers, user-language matching, blind `Neutral Brief` framing on Round 1 and every new sub-topic (with read-only scripts allowed), evidence-gated `Backstage Cross-Check` (1 round default, max 2 only on new script measurements or new code evidence), plain-language neutral clerk synthesis with raw output pointers, anti-sycophancy + mandatory source-vs-hypothesis tags, clarification/sign-off Codex bypass, and mandatory `--fresh` post-implementation `adversarial-review --spec <Resolution Brief>`.
- [ ] All controller behaviors are verified via vertical TDD cycles against the public CLI seam using a local loopback HTTP server stub.
