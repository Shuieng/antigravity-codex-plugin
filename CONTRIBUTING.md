# Contributing to `antigravity-codex-plugin`

## Local Development

```bash
./scripts/install_local.sh install --link   # live symlink dev mode
./scripts/install_local.sh install          # standalone runtime copy
./scripts/install_local.sh status
```

## Verification

All architectural invariants (Python 3.9+ stdlib-only imports/syntax, safety guardrails, canonical terminology, personal-path leaks, skill/rule budgets, and CLI/README parity) are enforced automatically:

```bash
python3 scripts/check_repo.py
python3 -m pytest -v
```

CI runs both commands across Python 3.9, 3.11, 3.12, and 3.13.

## Pull Request Workflow

1. Add failing tests first for behavioral changes or fixes.
2. Run `python3 scripts/check_repo.py && python3 -m pytest -v`.
3. For non-trivial changes, run a fresh adversarial audit before opening a PR:
   ```bash
   python3 skills/codex-delegate/scripts/codex_run.py adversarial-review --fresh --cwd . --base main
   ```
