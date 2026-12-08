---
name: codex-delegate
description: >-
  Drive Codex CLI as a complementary detail-obsessed partner through foreground
  human-language mediation (no 3-minute MCP timeouts). Use for explicit Codex
  delegation ("交给 Codex"), lightweight second-opinion checks on stubborn bugs
  or risky assumptions ("找搭档挑刺"), isolated Git worktree edits, fresh
  adversarial diff reviews, or inspecting run progress and cleaning worktrees.
---

# Asynchronous Codex Delegation (`codex-delegate`)

Drive `Codex Thread` runs via [codex_run.py](./scripts/codex_run.py) through `run_command` (never sync `codex` MCP tools, which hit a 3-minute cutoff). Run `python3 <skill_dir>/scripts/codex_run.py --help` (and `<subcmd> --help`) for exact flags, env vars, timeouts, and artifact redaction contracts. Subcommands: `status`, `runs`, `start`, `reply`, `fork`, `review`, `adversarial-review`, `cancel`, `cleanup`.

- **Scope tier**: Use a single read-only run for fast second-opinion checks (stubborn bugs, risky assumptions, pre-merge diff audits); escalate to [codex-roundtable](../codex-roundtable/SKILL.md) only for multi-turn human trade-off deliberation; answer simple localized questions directly in the foreground `Conversation`.
- **Model & effort**: Honor explicit user `--model` / `--reasoning-effort` overrides; otherwise inspect `status` once per `Conversation` and scale `--reasoning-effort`: `medium` (narrow lookup or single-file edit), `high` (multi-file diagnosis, standard `review`, `reply`/`fork`, scoped `--write`), `xhigh` (repo-wide root-cause hunts, `adversarial-review`).

## Workflow

1. **Enrich downward**: Before launching, inspect the workspace and frame a concrete brief stating goal, relevant file paths/state, hard guardrails, acceptance criteria, and open unknowns—never forward a bare vague question. Match the user's conversation language, strip meta-routing phrases, deliver via `--prompt-file` or stdin (`-`), require `file:line` grounding and explicit gap reporting, and forbid nested `agy`, `antigravity`, or `codex` CLI calls (do not invoke `agy`, `antigravity`, or nested `codex`).
2. **Launch asynchronously**: Run with `WaitMsBeforeAsync: 500` and `NotificationTimeoutSeconds: 900` (`1800` for `xhigh`). Work in parallel or end the turn for reactive wakeup; inspect live progress via `runs <run_id>` (never invent percentages). If truncated, read full `last_message.md`; if `partial=true` or non-succeeded, treat text strictly as unfinished notes, never a final verdict.
3. **Verify, filter, and translate upward**: Spot-check cited `file:line` claims against source code and drop ungrounded false positives. Lead with the bottom-line impact in plain cause-and-effect prose matching the user's language (unpacking necessary technical terms briefly on first mention), separate blockers from minor polish, and link `last_message.md` plus `thread_id`.
4. **Worktree edits & fresh post-plan audit**: Keep exploratory/review runs `read-only`; pass `--write` only when edits are authorized (`--in-place` only if explicitly requested). Before applying worktree edits to the primary branch, inspect `git -C <worktree_path> diff`, run tests, then run `cleanup <run_id>`. After implementing a settled `Resolution Brief`, audit in a brand-new `--fresh` thread:
   `python3 <skill_dir>/scripts/codex_run.py adversarial-review --fresh --spec <resolution_brief.md> --base <branch> --cwd <repo_root>` (add `--files <path>` for untracked targets).
