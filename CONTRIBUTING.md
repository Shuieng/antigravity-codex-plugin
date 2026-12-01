# Contributing to `antigravity-codex-plugin`

Thanks for your interest in improving `antigravity-codex-plugin`! This repository is intentionally lightweight, test-driven, and zero-dependency. Please follow the guidelines below so changes stay clean, portable, and easy to review.

## Local Development Setup

Clone the repository and link it into your local Antigravity plugin directory for live iteration:

```bash
git clone https://github.com/yss-off/antigravity-codex-plugin.git
cd antigravity-codex-plugin

# Developer symlink mode (changes take effect immediately)
./scripts/install_local.sh install --link
./scripts/install_local.sh status
```

When switching back to an isolated runtime copy (recommended for daily use):

```bash
./scripts/install_local.sh install
```

## Running Tests

The full test suite runs locally with `pytest` (no external network calls or live Codex runs required):

```bash
python3 -m pytest -v
```

CI verifies the suite across **Python 3.9, 3.11, 3.12, and 3.13**.

## Core Architectural Invariants

Most of these rules are enforced automatically by `tests/`:

1. **Python 3.9+ Standard Library Only**: Runtime scripts (`skills/codex-delegate/scripts/codex_run.py` and `skills/codex-roundtable/scripts/roundtable_ctl.py`) must never import third-party `pip` packages or use syntax incompatible with Python 3.9.
2. **Canonical Domain Terms ([GLOSSARY.md](GLOSSARY.md))**: Keep the exact six canonical terms (`Conversation`, `Codex Thread`, `Neutral Brief`, `Backstage Cross-Check`, `Roundtable Ledger`, `Resolution Brief`) without implementation leaks in `GLOSSARY.md`.
3. **Ultra-Thin Routing & Skill Budgets**:
   - `rules/AGENTS.md`: strictly 1–3 non-empty lines, zero YAML frontmatter.
   - `skills/codex-delegate/SKILL.md` and `skills/codex-roundtable/SKILL.md`: stay within the frontmatter and line-count budgets enforced in `tests/test_roundtable_ctl.py`.
4. **Safety Guardrails**: Never relax default `read-only` sandboxing, expose `--dangerously-bypass-approvals-and-sandbox`, reintroduce inline shell `--prompt` flags, or break `--write` Git worktree isolation.
5. **No Personal Paths**: Do not commit machine-specific home directory paths (`$HOME` expansions) or private cache outputs.
6. **Bilingual Parity**: When updating user-facing behavior or CLI subcommands, update both [README.md](README.md) and [README.zh-CN.md](README.zh-CN.md).

## Pull Request Workflow

1. Write failing tests first (TDD) for behavioral changes or bug fixes.
2. Run `python3 -m pytest -v` and confirm all tests pass.
3. For non-trivial changes, run a memory-isolated `--fresh` adversarial review against your branch before opening a PR:
   ```bash
   python3 skills/codex-delegate/scripts/codex_run.py adversarial-review --fresh --cwd . --base main
   ```
4. Open a Pull Request describing the motivation, behavior change, and verification evidence.
