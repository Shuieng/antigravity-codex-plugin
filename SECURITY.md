# Security Policy

## Supported Versions

Security fixes are maintained on the latest `main` branch and latest minor release:

| Version | Supported |
| :--- | :--- |
| `0.2.x` | Yes |
| `< 0.2.0` | No (please upgrade to latest `main` / `0.2.x`) |

## Built-In Execution Guardrails

`antigravity-codex-plugin` is designed to minimize blast radius when driving Codex CLI from Antigravity:

- **Forced Read-Only Default**: `start`, `reply`, `fork`, `review`, and `adversarial-review` explicitly inject `read-only` sandboxing on every invocation regardless of user defaults in `~/.codex/config.toml`.
- **No Sandbox Bypass Flags**: `-c/--config` overrides targeting sandbox or approval policies are rejected, `--add-dir` requires `--write`, and `--dangerously-bypass-approvals-and-sandbox` is never exposed.
- **Isolated `--write` Git Worktrees**: Delegated write operations default to temporary Git worktrees under `~/.cache/codex-delegate/worktrees/` so the primary checkout stays clean; non-Git directories fail fast unless `--in-place` is explicitly requested.
- **Safe Prompt Transport**: Prompts pass only via `stdin` or `--prompt-file` (never shell-interpolated inline arguments).
- **Process-Group Cleanup**: Subprocesses run in isolated process groups (`start_new_session=True`) so `cancel` and unhandled failures terminate the entire child tree.
- **Local State Privacy**: Run logs (`meta.json`, `events.jsonl`, `last_message.md`) and roundtable ledgers are stored locally under `~/.cache/codex-delegate/` (configurable via `CODEX_DELEGATE_CACHE_DIR`). Always redact tokens, hostnames, and proprietary code snippets before sharing logs in public issues.

## Reporting a Vulnerability

If you discover a security issue—such as sandbox escape, command injection, unsafe symlink handling in `install_local.sh`, or unintended writes outside isolated worktrees—please **do not** disclose exploit details in a public GitHub issue.

Instead:

1. Use GitHub's **Security → Advisories → Report a vulnerability** flow on this repository (private disclosure), if enabled; or
2. Open a minimal issue titled `[Security] Request private contact` without exploit details so a maintainer can coordinate a private report.

Please include a concise description of the affected component, reproduction steps, and potential impact. We aim to acknowledge reports within 72 hours and release a verified fix promptly.
