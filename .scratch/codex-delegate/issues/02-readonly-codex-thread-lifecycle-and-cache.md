# 02: Read-only Codex Thread lifecycle (`status`, `start`, `reply`, `fork`) and adaptive run cache

**What to build:** Deliver end-to-end read-only Codex CLI execution through the Delegation Runner CLI seam (`status`, `start`, `reply`, `fork`), resolving the launcher cleanly across environments, enforcing read-only sandboxing regardless of user `config.toml` defaults, delivering prompts over stdin or file handles, persisting per-run logs/outputs in an isolated user cache with automatic pruning, and returning full responses up to ~8 KB or structured previews plus paths for larger outputs.

**Blocked by:** 01: Bootstrap plugin repository, domain glossary, ADRs, and manifest

**Status:** ready-for-agent

- [ ] `status` resolves `CODEX_BIN` -> `~/.local/bin/codex` -> newest NVM `codex` -> system `PATH` without hardcoded personal paths, reporting binary resolution, proxy launcher presence, version, and parsed `config.toml` defaults.
- [ ] `start`, `reply`, and `fork` explicitly enforce `read-only` sandboxing (`-s read-only` on `exec`; `-c sandbox_mode="read-only"` on `resume`/`fork`), accept prompts via stdin or `--prompt-file`, support `--model`, `--reasoning-effort`, `--cwd`, `--add-dir`, `--image`, `--skip-git-repo-check`, and `-c` overrides, and default to unbounded execution time with optional `--timeout`.
- [ ] Every run writes `prompt.txt`, `last_message.md` (`-o`), `events.jsonl` (`--json`), `stderr.log`, and `meta.json` (recording `Codex Thread` ID, token usage, exit status, and paths) under the external cache root without dirtying repository Git status, and prunes expired/excess runs automatically.
- [ ] Responses <= ~8 KB return inline with a compact metadata header (`thread_id`, `run_id`, token summary, `last_message.md` path); responses > ~8 KB return a structured head/tail preview and exact `last_message.md` path.
- [ ] Behavior is covered via vertical TDD cycles against the public CLI entrypoint using a fake `codex` executable shim.
