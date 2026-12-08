# Security Policy

## Supported Versions

| Version | Supported |
| :--- | :--- |
| `0.2.x` / `main` | Yes |
| `< 0.2.0` | No |

## Enforcement

Execution guardrails (forced `read-only` default, `-c` sandbox/approval rejection, isolated `--write` Git worktrees, stdin/`--prompt-file` transport, process-group cleanup, `0700`/`0600` private state, and proxy credential redaction) are enforced in `codex_run.py`, `roundtable_ctl.py`, `scripts/check_repo.py`, and `tests/`.

## Reporting a Vulnerability

Do **not** disclose exploit details in a public GitHub issue.

1. Use GitHub's **Security → Advisories → Report a vulnerability** flow on this repository; or
2. Open a minimal issue titled `[Security] Request private contact` without exploit details.

Include the affected component, reproduction steps, and impact. We aim to acknowledge reports within 72 hours.
