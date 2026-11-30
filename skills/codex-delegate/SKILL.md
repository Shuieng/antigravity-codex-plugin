---
name: codex-delegate
description: >-
  Asynchronous Codex CLI delegation, stateful Codex Thread resume/fork, isolated
  Git worktree edits, read-only diff review, and fresh spec-grounded adversarial
  review without synchronous 3-minute MCP timeouts. Use when the user asks to
  delegate analysis or debugging to Codex ("ask Codex", "delegate to Codex",
  "second opinion from Codex", "让 Codex 分析", "交给 Codex", "问问 Codex"),
  continue or branch a Codex Thread ("reply to Codex thread", "fork Codex thread",
  "继续 Codex 线程", "分叉 Codex 线程"), run isolated worktree edits ("have Codex
  edit in a worktree", "让 Codex 在 worktree 修改"), run code or adversarial review
  ("Codex review", "adversarial review", "让 Codex 审查代码", "对抗性审查"), or check
  Codex status, cancel runs, or clean up delegated worktrees.
---

# Asynchronous Codex Delegation (`codex-delegate`)

Execute one-shot or multi-turn `Codex Thread` tasks, isolated worktree mutations, and read-only reviews in the background through [codex_run.py](./scripts/codex_run.py) (resolve `<skill_dir>` to the directory containing this `SKILL.md`).

- **Language rule**: Match the user's active conversation language in every user-facing response, synthesis, diff summary, and review report (e.g., Chinese when the user writes in Chinese, English when in English).
- **Execution boundary**: Invoke `codex_run.py` via `run_command` rather than synchronous `codex` MCP tools (3-minute hard wall-clock cutoff). Route structured three-party deliberations uniting User + Antigravity + Codex to [codex-roundtable](../codex-roundtable/SKILL.md).

## Subcommands & Dynamic Effort Selection

| Subcommand | Purpose & Key Flags |
| --- | --- |
| `status` | Preflight launcher chain (`$CODEX_BIN` -> `~/.local/bin/codex` -> NVM -> `PATH`), proxy wrapper, version, and `~/.codex/config.toml` defaults. |
| `start` | Start a new `Codex Thread` (`read-only` default; pass `--write` for isolated Git worktree, `--cwd <dir>`, `--prompt-file <path>`). |
| `reply <tid\|last>` | Continue an existing `Codex Thread` (`read-only` default; `--write` reuses the thread's live worktree unless `--new-worktree` is passed). |
| `fork <tid>` | Branch an existing `Codex Thread` into an independent `Codex Thread` to explore an alternative approach safely. |
| `review` | Read-only defect review (`--uncommitted` default, `--base <ref>`, `--commit <sha>`, `--title <str>`, or mutually exclusive custom prompt). |
| `adversarial-review` | Fresh read-only (`--fresh`) skeptical architecture/risk challenge with `file:line` severity grounding, optional `--spec <path>`, and `--base` / `--uncommitted` / `--commit`. |
| `cancel` | Atomically terminate active process groups (`<run_id>` or `--all`) via `SIGTERM` -> `SIGKILL` and mark `meta.json` `cancelled`. |
| `cleanup` | Remove temporary delegated Git worktrees (`<run_id>` or `--all`; `--force` overrides active-PID lock) and prune `codex-delegate/<run_id>` branches. |

**Model & reasoning-effort selection**: Honor any explicit `--model` or `--reasoning-effort` requested by the user first. Otherwise inspect `status` defaults and tailor `--reasoning-effort` (and `--model` when appropriate) dynamically to task complexity:
- `medium`: quick API/config lookups, localized questions, or narrow single-file edits.
- `high`: multi-file bug diagnosis, standard diff `review`, `reply`/`fork` follow-ups, and scoped `--write` implementations.
- `xhigh`: hard architectural or concurrency root-cause hunts, repository-wide audits, and `adversarial-review`.

## Workflow

### 1. Preflight & Safe Prompt Delivery

- Run `python3 <skill_dir>/scripts/codex_run.py status` (`WaitMsBeforeAsync: 5000`) once per `Conversation` when local CLI readiness or config defaults have not yet been checked.
- Deliver multi-line prompts, quotes, backticks, `$` variables, and math formulas via `--prompt-file <path>` or standard input (`-`) so shell escaping cannot corrupt prompt text.
- **Done when**: `status` reports `"ok": true` and the prompt is staged cleanly via file or stdin.

### 2. Asynchronous Launch & Reactive Completion

- Launch `start`, `reply`, `fork`, `review`, or `adversarial-review` via `run_command` with `WaitMsBeforeAsync: 500` and `NotificationTimeoutSeconds: 900` (`1800` for `xhigh` audits).
- Perform independent local work in parallel or end the turn immediately so the `Conversation` wakes reactively when the task finishes; wait on task notifications rather than polling loops or shell `sleep`.
- When a run returns `[TRUNCATED: ...]`, read the saved `output=<last_message.md>` file directly whenever full detail is needed. To abort an active run, execute `python3 <skill_dir>/scripts/codex_run.py cancel <run_id>`.
- **Done when**: The `[codex-delegate | run_id=... | thread_id=... | status=succeeded | ... | output=<last_message.md>]` envelope is received and verified.

### 3. Isolated `--write` Worktree Diff-Audit & Cleanup

- Keep every exploratory, Q&A, and review run `read-only`. Pass `--write` only when workspace edits are authorized.
- `--write` isolates mutations inside `<cache_dir>/worktrees/<run_id>` (`worktree=<path>` in the output header) leaving the caller's checkout untouched, and fails fast in non-Git directories unless `--write --in-place` is explicitly requested.
- Audit every delegated worktree before touching the user's primary branch:
  1. Inspect `git -C <worktree_path> status` and `git -C <worktree_path> diff`.
  2. Run relevant tests against the worktree or after applying verified changes to the target checkout.
  3. Run `python3 <skill_dir>/scripts/codex_run.py cleanup <run_id>` (or `cleanup --all`) once changes are applied or discarded.
- **Done when**: Delegated diffs are verified by tests, applied cleanly (if accepted), and temporary worktrees are removed via `cleanup`.

### 4. Standard `review` vs Fresh `adversarial-review`

- Use `review` (`--uncommitted`, `--base <branch>`, `--commit <sha>`, or standalone custom prompt) for routine bug and regression checks.
- Use `adversarial-review --fresh` (`--spec <path>`, optional `--base <ref>` / `--uncommitted` / `--commit <sha>`, optional `--prompt-file` focus) to challenge architectural assumptions, rollback hazards, and edge cases with concrete `file:line` citations.
- After implementing a settled `Resolution Brief` from [codex-roundtable](../codex-roundtable/SKILL.md), always run `python3 <skill_dir>/scripts/codex_run.py adversarial-review --fresh --spec <resolution_brief.md> --cwd <repo_root>` so a brand-new `Codex Thread` audits the implementation without co-design confirmation bias.
- **Done when**: Every surfaced finding is cross-checked against repository `file:line` evidence and summarized in the user's conversation language with `thread_id` and `last_message.md`.
