# Changelog

All notable changes to `antigravity-codex-plugin` are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.2.0] - 2026-12-01

### Added
- **ADR 0003 — Complementary Dual-Model Pairing & Foreground Mediation**: Reframed plugin positioning, routing, and skills around pairing Antigravity's plain-language host assistant with Codex (`1 + 1 > 2`), enriching underspecified requests downward, verifying claims & filtering false alarms upward, and preserving raw `last_message.md` transcripts.
- **Proactive Second-Opinion Routing**: Expanded `rules/AGENTS.md` (within its strict ≤ 3-line budget) and `codex-delegate` to support lightweight second-opinion checks on stubborn bugs, high-risk assumptions, and pre-merge diff audits.
- **Live Run Inspection (`codex_run.py runs`)**: Added `runs [run_id] [--active] [--last] [--limit N] [--json]` to inspect elapsed time, completed commands, stale-PID detection, and `partial_output` markers on demand.
- **Tiered Parallel Blind Investigation (`codex-roundtable`)**: Added complexity-tiered research guidance (direct lookup for 1–2 file narrow questions; 2–3 non-overlapping read-only sub-tracks for broad multi-module debates) with a single targeted gap-fill pass.
- **Bilingual Ledger & Review Alignment (`--lang auto|en|zh`)**: Added automatic EN/ZH template rendering across `Roundtable Ledger`, `handoff_brief.md`, `resolution_brief.md`, and `adversarial-review --lang`, while keeping JSON schema keys stable English.
- **GitHub Community & CI Matrix**: Added Python 3.9 / 3.11 / 3.12 / 3.13 GitHub Actions matrix, Before vs. After README showcase, refreshed dual-theme SVGs and `social-preview.png`, `CHANGELOG.md`, `CONTRIBUTING.md`, `SECURITY.md`, and structured Issue/PR templates.

### Changed
- **Keyed Ledger Upsert & Scope Preservation**: `roundtable_ctl.py` now upserts keyed entries (`D1:`, `H1:`, with optional `[Grounded: ...]` / `[Hypothesis: ...]` provenance prefixes) instead of stacking stale revisions, promotes open claims and verified facts into independent top-level sections, and preserves `core_question`, `scope_guardrails`, `affected_scope`, and `verification_criteria` across `show`, `rotate-check`, and `resolve`.
- **Hardened Partial-Output & Failure Handling**: `codex_run.py` now tracks `turn.completed` in `events.jsonl` fallback to flag truncated runs with `partial=true` and `[PARTIAL / UNFINISHED OUTPUT]`, avoids Python 3.13 broken-pipe exit code 120 on startup stderr locators, unconditionally terminates child process groups on unhandled runner exceptions, and keeps live finalizing `runner_pid`s active until `meta.json` finishes writing.

## [0.1.0] - 2026-12-01

### Added
- Initial public release of `antigravity-codex-plugin` with zero third-party `pip` runtime dependencies (Python 3.9+ standard library only).
- Asynchronous `codex-delegate` runner (`codex_run.py`) with process-group isolation (`start_new_session=True`), forced read-only sandboxing, isolated `--write` Git worktrees, stdin/`--prompt-file` transport, and `--fresh` memory-isolated adversarial reviews.
- Evidence-gated `codex-roundtable` controller (`roundtable_ctl.py`) with Three-Bucket `Roundtable Ledger`, context/token thread rotation checks, dedicated roundtable `Conversation` spawning, and `Resolution Brief` generation.
- Local installer (`scripts/install_local.sh`) supporting clean runtime copies, `--link` developer mode, status checks, and backup/restore rollback.

[0.2.0]: https://github.com/yss-off/antigravity-codex-plugin/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/yss-off/antigravity-codex-plugin/releases/tag/v0.1.0
