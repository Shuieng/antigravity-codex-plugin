---
name: codex-delegate
description: >-
  Delegate tasks to Codex CLI asynchronously without 3-minute MCP timeouts.
  Use to ask Codex for analysis or debugging ("delegate to Codex", "交给 Codex"),
  resume or fork a Codex Thread ("reply/fork Codex thread", "继续/分叉 Codex 线程"),
  edit in an isolated Git worktree ("Codex edit in worktree", "让 Codex 修改"),
  run code or adversarial review ("Codex review", "对抗性审查"), or check status,
  cancel runs, and clean up worktrees.
---

# Asynchronous Codex Delegation (`codex-delegate`)

Execute one-shot or multi-turn `Codex Thread` tasks, isolated worktree mutations, and read-only reviews in the background through [codex_run.py](./scripts/codex_run.py) (resolve `<skill_dir>` to the directory containing this `SKILL.md`).

- **Language & terminology rule**: Match the user's active conversation language across delegated prompts and every user-facing response, synthesis, diff summary, and review report, translating compressed technical output into clear, everyday prose anchored to established repository terminology.
- **Execution boundary**: Invoke `codex_run.py` via `run_command` rather than synchronous `codex` MCP tools (3-minute wall-clock cutoff). Route three-party deliberations uniting User + Antigravity + Codex to [codex-roundtable](../codex-roundtable/SKILL.md).

## Subcommands & Dynamic Effort Selection

| Subcommand | Purpose & Key Flags |
| --- | --- |
| `status` | Preflight launcher chain, live TCP proxy reachability (`proxy_url`, `proxy_reachable`), version, and `~/.codex/config.toml` defaults. |
| `start` | Start a `Codex Thread` (`read-only` default; `--fresh` disables Codex persistent memories by default unless `--with-memories` is passed; `--write` isolates edits in a Git worktree). |
| `reply <tid\|last>` | Continue a `Codex Thread` (`read-only` default, automatically inspecting the thread's live worktree; `--write` reuses it unless `--new-worktree` is set). |
| `fork <tid>` | Branch a `Codex Thread` into an independent `Codex Thread` (`--write` allocates a fresh isolated worktree by default). |
| `review` | Read-only defect review (`--uncommitted` default, `--base <ref>`, `--commit <sha>`, `--title <str>`, or mutually exclusive custom instructions). |
| `adversarial-review` | Fresh read-only (`--fresh`, memories disabled by default) skeptical architecture/risk challenge with `file:line` grounding, `--spec <path>`, `--files <path>` (untracked-file aware), and `--base` / `--uncommitted` / `--commit`. |
| `cancel` | Terminate active process groups (`<run_id>` or `--all`) via `SIGTERM` -> `SIGKILL` and mark `meta.json` `cancelled` (never overwriting terminal runs). |
| `cleanup` | Remove managed `<cache_dir>/worktrees/<run_id>` worktrees (`<run_id>` or `--all`; `--force` overrides active-PID lock) and prune temporary branches. |

**Model & reasoning-effort selection**: Honor explicit user `--model` or `--reasoning-effort` overrides first; otherwise inspect `status` defaults and scale `--reasoning-effort` to task complexity:
- `medium`: localized API/config lookups, narrow questions, or small single-file edits.
- `high`: multi-file bug diagnosis, localized section/module reviews, standard diff `review`, `reply`/`fork` follow-ups, and scoped `--write` changes.
- `xhigh`: repository-wide architectural or concurrency root-cause hunts and `adversarial-review` (specify concise output targets in prompts to avoid long generation tails).

## Workflow

### 1. Preflight & Stdin/File Prompt Delivery

- Run `python3 <skill_dir>/scripts/codex_run.py status` (`WaitMsBeforeAsync: 5000`) once per `Conversation` when local CLI readiness or config defaults are unknown.
- Deliver prompts via `--prompt-file <path>` or standard input (`-` / heredoc) so multi-line text, quotes, backticks, `$` variables, and math formulas pass through uncorrupted. Strip meta-routing instructions (such as *"ask Codex / discuss with Antigravity"*) and state that Codex should answer directly from repository evidence—do not invoke `agy`, `antigravity`, or nested `codex` CLIs.
- **Done when**: `status` reports `"ok": true` and the prompt is staged via file or stdin.

### 2. Asynchronous Launch & Reactive Completion

- Launch `start`, `reply`, `fork`, `review`, or `adversarial-review` via `run_command` with `WaitMsBeforeAsync: 500` and `NotificationTimeoutSeconds: 900` (`1800` for `xhigh` audits).
- Perform independent local work in parallel or end the turn immediately so the `Conversation` wakes reactively when the background task finishes. While running, live `thread_id` and throttled `progress` counters are persisted in `<cache_dir>/runs/<run_id>/meta.json` alongside streaming `events.jsonl`.
- **Codex Desktop visibility note**: `codex exec` runs are intentionally excluded from the Codex Desktop sidebar (`source='exec'`). To inspect or attach in a server terminal, run `codex resume --include-non-interactive` or `codex resume <thread_id>`.
- When output returns `[TRUNCATED: ...]`, read `output=<last_message.md>` directly for full detail. Note non-fatal `warnings` (such as unsupported `service_tier`) in `meta.json`. Abort unneeded active runs via `python3 <skill_dir>/scripts/codex_run.py cancel <run_id>`.
- **Done when**: The `[codex-delegate | run_id=... | thread_id=... | status=succeeded | ... | net_in=... | output=<last_message.md>]` envelope is received.

### 3. Isolated `--write` Worktree Diff-Audit & Cleanup

- Keep exploratory, Q&A, and review runs `read-only`. Pass `--write` (and `--add-dir` if extra writable roots are needed) only when workspace edits are authorized.
- `--write` isolates mutations inside `<cache_dir>/worktrees/<run_id>` leaving the caller's checkout clean, and rejects non-Git directories unless `--write --in-place` is explicitly requested.
- Audit every delegated worktree before touching the user's primary branch:
  1. Inspect `git -C <worktree_path> status` and `git -C <worktree_path> diff`.
  2. Run relevant tests against the worktree or after applying verified changes.
  3. Run `python3 <skill_dir>/scripts/codex_run.py cleanup <run_id>` (or `cleanup --all`) once changes are applied or discarded.
- **Done when**: Delegated diffs pass verification tests, accepted edits are applied cleanly, and temporary worktrees are removed via `cleanup`.

### 4. Standard `review` vs Fresh `adversarial-review`

- Use `review` (`--uncommitted`, `--base <branch>`, `--commit <sha>`, or standalone custom stdin/`--prompt-file` instructions) for routine bug and regression checks.
- Use `adversarial-review --fresh` (`--spec <path>`, `--files <path>` when targets may be untracked in Git, `--base <branch>` / `--uncommitted` / `--commit <sha>`, optional stdin/`--prompt-file` focus; clean feature branches auto-detect `<merge_base>..HEAD` when selectors are omitted) to challenge assumptions, rollback hazards, and edge cases with `file:line` citations.
- After implementing a settled `Resolution Brief` from [codex-roundtable](../codex-roundtable/SKILL.md), run:
  `python3 <skill_dir>/scripts/codex_run.py adversarial-review --fresh --spec <resolution_brief.md> --base <branch> --cwd <repo_root>`
  (pass repeatable `--files <path>` if modified files are untracked in Git so the reviewer reads them directly instead of seeing an empty `git diff`) so a brand-new `Codex Thread` with memories disabled audits the change free of co-design confirmation bias.
- **Done when**: Every surfaced finding is verified against repository `file:line` evidence and reported in the user's conversation language with `thread_id` and `last_message.md`.
