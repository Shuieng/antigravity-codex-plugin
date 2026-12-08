# Changelog

All notable changes to `antigravity-codex-plugin` are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.2.3] - 2026-12-08

### Added
- **Configurable Inline Truncation Ceiling (`CODEX_DELEGATE_MAX_INLINE_BYTES`, `codex_run.py`)**: Added optional `CODEX_DELEGATE_MAX_INLINE_BYTES` environment-variable fallback for `--max-inline-bytes` (explicit CLI flag takes precedence; positive integers only, defaulting to `8192`), documented in CLI `--help` epilogs and both READMEs (#1).
- **Guarded Optional Python 3.11+ Stdlib Lint Support (`scripts/check_repo.py`)**: Extended the repository stdlib-only AST linter to permit optional Python 3.11+ stdlib modules (`tomllib`) strictly inside `try`/`except ImportError` guards so Python 3.9 compatibility remains enforced (#1).
- **Plugin Update & Release Notification Guide (`README.md`, `README.zh-CN.md`)**: Documented manual upgrade commands (`agy plugin install` in-place overwrite and `install_local.sh` workflows), `agy plugin list` version inspection, and GitHub **Watch → Custom → Releases** subscriptions for GitHub-installed plugins.

### Fixed
- **Multiline TOML `config.toml` Default Parsing (`codex_run.py`)**: Switched `read_codex_config_defaults` to Python 3.11+ stdlib `tomllib` (normalizing dates and non-finite floats while excluding table/array-of-table values) with a hardened Python 3.9/3.10 fallback scanner tracking multiline strings and multiline array bracket depth (#1).

## [0.2.2] - 2026-12-08

### Added
- **Offline Model Catalog, Expanded Reasoning Efforts & `--service-tier` (`codex_run.py`)**: `status` now reads `$CODEX_HOME/models_cache.json` offline via bounded `fd` checks (degrading cleanly to `config.toml` defaults without network refreshes), promotes top-level `service_tier` defaults (handling quoted/Unicode-escaped keys and ignoring multiline string bodies), expands `--reasoning-effort` to 8 levels (`none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`, `ultra`), and adds `--service-tier` forwarding (`-c service_tier="..."`) with full TOML key-path conflict rejection against top-level `-c service_tier=...`.
- **Optional `--idle-timeout` Watchdog with Byte-Level Dual Heartbeat (`codex_run.py`)**: Added opt-in `--idle-timeout <seconds>` (disabled by default to preserve unbounded runs) tracking raw stdout/stderr byte arrival and bounded asynchronous discovery / size-growth tracking of the run's exact `-<thread_id>.jsonl` rollout file (pre-bound baselines for `reply`, strict post-`thread.started` binding for `fork`), unified locked terminal verdicting (`timeout_reason: "wall"|"idle"`, exit `124`, cancel precedence), and post-finalize signal handler restoration so blocked stdout cannot hold worktree locks on `SIGTERM`.
- **Fail-Closed Sandbox Ceiling, Exact `windows.sandbox` Blocking & Recursion Guard (`codex_run.py`)**: Added `CODEX_DELEGATE_MAX_SANDBOX` (`read-only` / `workspace-write`, rejecting invalid settings or unauthorized write requests before worktree creation while preserving read-only `reply` worktree inspection), upgraded `ConfigOverrideScanner` to full decoded TOML key paths so `windows.sandbox` is blocked without false-blocking `mcp_servers.sandbox.*`, and added `CODEX_DELEGATE_DEPTH` enforcement to block nested recursive runner calls.
- **Process Environment Hygiene & macOS `Codex.app` Fallback (`codex_run.py`)**: Stripped inherited `CODEX_THREAD_ID` and `CODEX_SESSION_ID` from child environments, set `NO_COLOR=1`, added macOS `Codex.app` launcher fallback candidates after `PATH`, and fixed `resolve_underlying_codex` so direct binaries are not misreported as wrappers.
- **Executable Repository Lints & CI Gate (`scripts/check_repo.py`, `tests/test_repo_lint.py`, `AGENTS.md`)**: Added a zero-dependency repository contract linter wired into GitHub Actions CI verifying Python 3.9 syntax & stdlib-only imports, shell syntax & executable bits, forbidden flags, CLI `--help` contracts, canonical `GLOSSARY.md` terminology, personal-path hygiene, rule/skill/root budgets, and `plugin.json`/`CHANGELOG.md` version parity.

### Fixed
- **End-to-End Proxy Credential Redaction (`codex_run.py`)**: Fixed `redact_proxy_url` crashes on invalid ports, staged Codex `-o` output into a private temporary file before atomic sanitized publication to `last_message.md` (with honest `output=none` and failure reporting on publish errors), and applied credential masking before truncation and persistence across `stderr.log` (cross-chunk & EOF-safe), `last_message_preview`, `meta.json`, stdout envelopes, `status`, `runs`/`cancel`/`cleanup`, and tracebacks while keeping `events.jsonl` verbatim as a local forensic artifact.
- **Resolved `Roundtable Ledger` Rendering (`roundtable_ctl.py`)**: Rendered resolved ledgers' empty open-tradeoff sections as resolved (`all resolved` / `已全部结案`) instead of `none yet`.

### Changed
- **Ablation-Backed Agent Context Pruning & Expanded Test Suite**: Removed obsolete `docs/agents/domain.md`, pruned redundant prose from `SKILL.md` files and community templates while adding a minimal 4-line root `AGENTS.md` and richer CLI `--help` epilogs, and expanded automated test coverage from 100 to 205 passing tests across Python 3.9–3.13.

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

[0.2.3]: https://github.com/yss-off/antigravity-codex-plugin/compare/v0.2.2...v0.2.3
[0.2.2]: https://github.com/yss-off/antigravity-codex-plugin/compare/v0.2.1...v0.2.2
[0.2.1]: https://github.com/yss-off/antigravity-codex-plugin/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/yss-off/antigravity-codex-plugin/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/yss-off/antigravity-codex-plugin/releases/tag/v0.1.0
