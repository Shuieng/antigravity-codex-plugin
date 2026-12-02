# Changelog

All notable changes to `antigravity-codex-plugin` are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.2.1] - 2026-12-02

### Fixed
- **Worktree Locking & Metadata Concurrency (`codex_run.py`)**: Held exclusive worktree locks continuously through status re-verification and removal (preserving lock-file inodes), acquired shared locks prior to `git worktree add`, rejected symlinked `<cache>/worktrees` and `<cache>/runs` directories, rolled back newly created worktrees on initialization errors, and unified all `meta.json` mutations onto locked read-modify-write (`update_run_meta_atomic`).
- **Process-Group Cleanup & Non-UTF-8 `/proc` Resilience (`codex_run.py`)**: Reaped surviving grandchild process-group members after child-leader exit, marked incomplete log drains with explicit warnings and `partial_output=true`, and decoded `/proc/*/stat` with `errors="replace"` so non-UTF-8 process names cannot abort completion.
- **Strict TOML `-c/--config` Validation (`codex_run.py`)**: Added fail-closed TOML key/escape decoding (`\uXXXX`, `\UXXXXXXXX`, quoted dotted keys, recursive inline tables/arrays, multiline string values, and array comments) in Python 3.9+ stdlib.
- **Roundtable Locking, Rotation, RPC Fallback & Generation Guard (`roundtable_ctl.py`)**: Protected `init` under `.ledger.lock`, decoupled `context_utilization` (≥ 70%) rotation checks from `--token-threshold`, caught `http.client.HTTPException` / `IncompleteRead` on both normal and `HTTPError` RPC bodies, and added `ledger_generation` + `--expected-generation` guards on `show` and `resolve` to block stale Conversations from rebinding or resolving reset ledgers.
- **Transactional Local Installer & Path Hardening (`scripts/install_local.sh`)**: Preserved trailing newlines across `REPO_ROOT` and path canonicalization, normalized `.` / `..` across non-existent path components before overlap guards, unified `install` and `uninstall` onto an atomic directory lock (`.install.lock/` with kernel `flock` and `.backup.lock` isolation), switched to staged transactional installs with `committed` truth markers and crash recovery, and preserved hardlinks/xattrs on same-filesystem standalone skill backups.

### Changed
- **Streaming Event Parsing & Private Cache Permissions**: Switched `codex_run.py` to single-pass streaming event parsing (`EventStreamAccumulator`) with a 64 KiB in-memory stderr tail and `io.StringIO` line splitting parity (`U+2028`/`U+2029` safe); tightened newly created cache directories and sensitive files to `0700`/`0600` (`O_NOFOLLOW`) without mutating pre-existing shared cache roots.
- **Test Coverage & Strict CLI Stub**: Upgraded the fake Codex CLI stub in `tests/test_codex_run.py` to validate subcommand grammar and option legality (and guarded upstream `review --title` requiring `--commit`), expanding the automated test suite from 53 to 100 passing tests.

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

[0.2.1]: https://github.com/yss-off/antigravity-codex-plugin/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/yss-off/antigravity-codex-plugin/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/yss-off/antigravity-codex-plugin/releases/tag/v0.1.0
