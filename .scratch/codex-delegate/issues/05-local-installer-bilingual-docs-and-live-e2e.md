# 05: Non-destructive local plugin installer, bilingual open-source docs, and live >3-minute E2E verification

**What to build:** Deliver the idempotent local installer/uninstaller with automatic backup/restore of prior standalone `codex-roundtable` skills, English `README.md` and Chinese `README.zh-CN.md`, two-axis `code-review` across the integration branch, live Antigravity `GetAllPlugins` mount verification, and full live E2E acceptance including isolated `--worktree` mutation, refactored roundtable execution, and a real >3-minute deep-reasoning stress run without timeout cutoff.

**Blocked by:** 03: Isolated worktree mutations, process-group cancellation, cleanup, and cleanup/review engines (`review` & `adversarial-review`), 04: Three-Bucket Roundtable Ledger, dedicated Conversation spawner, Resolution Brief, and refactored roundtable skill

**Status:** resolved

- [x] `scripts/install_local.sh` (`install` / `uninstall` / `status`) links only clean runtime assets (`plugin.json`, `README.md`, `assets`, `rules`, `skills`) into `${GEMINI_CONFIG_DIR:-$HOME/.gemini/config}/plugins/codex-delegate/`, backs up any existing standalone `skills/codex-roundtable` into `${XDG_CACHE_HOME:-$HOME/.cache}/codex-delegate/backup/` before removal, and restores it cleanly on `uninstall`—covered by automated tests against a temporary `$HOME`.
- [x] `README.md` (English) and `README.zh-CN.md` (Chinese) document installation, architecture, `codex-delegate` commands, `codex-roundtable` workflow, safety guardrails, and references to `GLOSSARY.md` and `docs/adr/`.
- [x] Two-axis `code-review` (Standards + Spec) passes on the integration branch with all actionable findings resolved.
- [x] Live host verification confirms `GetAllPlugins` loads `codex-delegate` with both skills and rules cleanly, live `status`/`start`/`reply`/`fork`/`review`/`adversarial-review`/`--worktree`/`cleanup` and `roundtable_ctl.py` succeed, and a real >3-minute Codex run finishes via background wakeup with full output captured (verified live at 294s elapsed with `xhigh` `adversarial-review`).
