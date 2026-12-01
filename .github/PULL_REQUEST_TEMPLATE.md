## Summary

- What changed and why?

## Related Issue / ADR

- Fixes # (or references `docs/adr/...`)

## Verification

- [ ] `python3 -m pytest -v` passes locally
- [ ] For non-trivial changes, ran `--fresh` adversarial review (`codex_run.py adversarial-review --fresh --cwd . --base main`)

## Checklist

- [ ] Runtime scripts remain Python 3.9+ standard library only (zero third-party `pip` dependencies)
- [ ] Preserves canonical `GLOSSARY.md` terms, `rules/AGENTS.md` (≤ 3 lines, no frontmatter), and safety guardrails
- [ ] No hardcoded machine-specific home directory paths
- [ ] Updated `README.md`, `README.zh-CN.md`, and `CHANGELOG.md` if user-facing behavior changed
