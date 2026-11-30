# Enforce Evidence-Gated Two-Round Cross-Checks and Fresh Post-Implementation Review

Unstructured multi-turn AI roundtables suffer from prompt anchoring, sycophantic consensus, unbounded debate loops, context-compaction amnesia, and co-author confirmation bias when the same `Codex Thread` that shaped a plan later reviews its own implementation. We frame every opening prompt and new sub-topic as a blind `Neutral Brief`, cap `Backstage Cross-Check` exchanges at one round by default (allowing a second and final round strictly when new script measurements or new code evidence emerge), persist state in a disk-backed `Roundtable Ledger`, and require post-implementation `adversarial-review` to run in a brand-new `--fresh` `Codex Thread` audited against the settled `Resolution Brief`.

## Consequences

- Factual code misreads are reconciled backstage with verifiable evidence while genuine normative trade-offs surface cleanly to the human without multi-round rhetorical drift.
- Post-implementation review sacrifices implicit conversational memory from the design thread on purpose: the `--fresh` `Codex Thread` evaluates the diff solely against the code and the written `Resolution Brief`, catching unstated assumptions and regressions without co-design bias.
