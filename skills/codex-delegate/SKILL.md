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

Pair the foreground host assistant in the Antigravity `Conversation` (big-picture framing, source verification, plain-language explanation) with a background `Codex Thread` (relentless code excavation, edge-case hunting, isolated edits) through [codex_run.py](./scripts/codex_run.py) (resolve `<skill_dir>` to the directory containing this `SKILL.md`).

- **Foreground human-mediation rule (ADR-0003)**: Match the user's active conversation language across delegated prompts and every user-facing synthesis, diff summary, and review report. Keep Codex prompts dense and exact on repository terminology and `file:line` evidence backstage; never dump compressed machine shorthand onto the user—reconstruct verified findings into everyday cause-and-effect prose backed by clickable `last_message.md` links.
- **Execution boundary & lightweight second-opinion tier**: Invoke `codex_run.py` via `run_command` rather than synchronous `codex` MCP tools (3-minute wall-clock cutoff). Use a single read-only `codex-delegate` run for fast second-opinion checks (stubborn bugs, risky assumptions, pre-merge diff audits); escalate to [codex-roundtable](../codex-roundtable/SKILL.md) only when multi-turn human trade-off deliberation and a durable ledger are needed, and answer simple localized questions directly in the foreground.

## Subcommands & Dynamic Effort Selection

| Subcommand | Purpose & Key Flags |
| --- | --- |
| `status` | Preflight launcher chain, live TCP proxy reachability (`proxy_url`, `proxy_reachable`), version, and `~/.codex/config.toml` defaults. |
| `runs` | Inspect active or recent Codex runs (`runs [run_id]`, `--active`, `--last`, `--limit N`, `--json`) for verified elapsed time, completed commands, and `partial_output` flags. |
| `start` | Start a `Codex Thread` (`read-only` default; `--fresh` disables Codex persistent memories by default unless `--with-memories` is passed; `--write` isolates edits in a Git worktree). |
| `reply <tid\|last>` | Continue a `Codex Thread` (`read-only` default, automatically inspecting the thread's live worktree; `--write` reuses it unless `--new-worktree` is set). |
| `fork <tid>` | Branch a `Codex Thread` into an independent `Codex Thread` (`--write` allocates a fresh isolated worktree by default). |
| `review` | Read-only defect review (`--uncommitted` default, `--base <ref>`, `--commit <sha>`, `--title <str>`, or mutually exclusive custom instructions). |
| `adversarial-review` | Fresh read-only (`--fresh`, memories disabled by default) skeptical architecture/risk challenge with `file:line` grounding, `--spec <path>`, `--files <path>` (untracked-file aware), `--lang <auto\|en\|zh>`, and `--base` / `--uncommitted` / `--commit`. |
| `cancel` | Terminate active process groups (`<run_id>` or `--all`) via `SIGTERM` -> `SIGKILL` and mark `meta.json` `cancelled` (never overwriting terminal runs). |
| `cleanup` | Remove managed `<cache_dir>/worktrees/<run_id>` worktrees (`<run_id>` or `--all`; `--force` overrides active-PID lock) and prune temporary branches. |

**Model & reasoning-effort selection**: Honor explicit user `--model` or `--reasoning-effort` overrides first; otherwise inspect `status` defaults and scale `--reasoning-effort` to task complexity:
- `medium`: localized API/config lookups, narrow second-opinion checks, or small single-file edits.
- `high`: multi-file bug diagnosis, localized section/module reviews, standard diff `review`, `reply`/`fork` follow-ups, and scoped `--write` changes.
- `xhigh`: repository-wide architectural or concurrency root-cause hunts and `adversarial-review` (specify concise output targets in prompts to avoid long generation tails).

## Workflow

### 1. Preflight & Context-Rich Downward Framing

- Run `python3 <skill_dir>/scripts/codex_run.py status` (`WaitMsBeforeAsync: 5000`) once per `Conversation` when local CLI readiness or config defaults are unknown.
- **Enrich underspecified user prompts before launching**: When the user expresses a conversational goal or hunch, quickly inspect the workspace first to stage a concrete brief stating **the goal, relevant file paths and repo state, hard boundaries/guardrails (e.g., read-only or untouched datasets), acceptance criteria, and open unknowns**—never forward a bare vague question.
- Deliver prompts via `--prompt-file <path>` or standard input (`-` / heredoc) so multi-line text, quotes, backticks, `$` variables, and math formulas pass through uncorrupted. Strip meta-routing instructions (such as *"ask Codex / discuss with Antigravity"*), instruct Codex to ground claims in repository `file:line` evidence and disclose remaining gaps explicitly rather than looping, and state clearly: do not invoke `agy`, `antigravity`, or nested `codex` CLIs.
- **Done when**: `status` reports `"ok": true` and a context-complete, anti-recursion prompt is staged via file or stdin.

### 2. Asynchronous Launch, Progress Visibility & Complete Retrieval

- Launch `start`, `reply`, `fork`, `review`, or `adversarial-review` via `run_command` with `WaitMsBeforeAsync: 500` and `NotificationTimeoutSeconds: 900` (`1800` for `xhigh` audits). Each run emits an immediate stderr startup locator (`run_id`, `meta`, `runs`, `cancel`).
- Perform independent local work in parallel or end the turn so the `Conversation` wakes reactively on completion. During multi-minute runs (or whenever the user asks for status), inspect verified progress with `python3 <skill_dir>/scripts/codex_run.py runs <run_id>` (or `runs --active`) and report elapsed time and completed commands—never fabricate percentages or forward raw preview fragments.
- **Codex Desktop visibility note**: `codex exec` runs are intentionally excluded from the Codex Desktop sidebar (`source='exec'`). To inspect or attach in a server terminal, run `codex resume --include-non-interactive` or `codex resume <thread_id>`.
- **Mandatory full-read & partial-output gate**: Whenever the envelope reports `[TRUNCATED: ...]`, read the full `output=<last_message.md>` before synthesizing. Whenever `partial=true` or `status != succeeded`, treat any returned text strictly as unfinished intermediate notes—never as a final verdict—and surface failure diagnostics cleanly. Abort unneeded active runs via `python3 <skill_dir>/scripts/codex_run.py cancel <run_id>`.
- **Done when**: The complete `last_message.md` (if non-empty) and terminal status (`succeeded` vs `partial=true` / failure) are verified.

### 3. Foreground Verification, Noise Filtering & Plain-Language Delivery

- **Apply to every completed run** (`start`, `reply`, `fork`, `review`, `adversarial-review`):
  1. **Verify against primary code & filter noise**: Spot-check cited `file:line` claims directly against repository files and drop ungrounded or over-pedantic false positives before speaking to the user.
  2. **Reconstruct into plain human prose**: Open with a clear bottom-line takeaway on what verified findings mean for the user's goal, explain why in everyday cause-and-effect prose (unpacking necessary technical terms in half a plain sentence on first mention), separate must-fix blockers from minor polish, and link `last_message.md` plus `thread_id` for raw inspection.
- **Isolated `--write` worktree diff-audit & cleanup**: Keep exploratory, Q&A, and review runs `read-only`. Pass `--write` (and `--add-dir` if extra writable roots are needed) only when workspace edits are authorized (`--write` isolates mutations inside `<cache_dir>/worktrees/<run_id>` and rejects non-Git directories unless `--write --in-place` is explicitly requested). Before touching the user's primary branch:
  1. Inspect `git -C <worktree_path> status` and `git -C <worktree_path> diff`.
  2. Run relevant tests against the worktree or after applying verified changes.
  3. Run `python3 <skill_dir>/scripts/codex_run.py cleanup <run_id>` (or `cleanup --all`) once changes are applied or discarded.
- **Done when**: Surfaced claims are source-verified, filtered, and delivered in plain human prose with `thread_id` and `last_message.md`, and any delegated worktree is verified and cleaned up.

### 4. Standard `review` vs Fresh `adversarial-review`

- Use `review` (`--uncommitted`, `--base <branch>`, `--commit <sha>`, or standalone custom stdin/`--prompt-file` instructions) for routine bug and regression checks; note that Codex CLI `review` treats diff selectors and custom prompts as mutually exclusive.
- Use `adversarial-review --fresh` (`--spec <path>`, `--files <path>` when targets may be untracked in Git, `--lang <auto|en|zh>`, `--base <branch>` / `--uncommitted` / `--commit <sha>`, optional stdin/`--prompt-file` focus; clean feature branches auto-detect `<merge_base>..HEAD` when selectors are omitted) to combine diff targets with specifications, language alignment, and skeptical risk hunting.
- After implementing a settled `Resolution Brief` from [codex-roundtable](../codex-roundtable/SKILL.md), run:
  `python3 <skill_dir>/scripts/codex_run.py adversarial-review --fresh --spec <resolution_brief.md> --base <branch> --cwd <repo_root>`
  (pass repeatable `--files <path>` if modified files are untracked in Git so the reviewer reads them directly instead of seeing an empty `git diff`) so a brand-new `Codex Thread` with memories disabled audits the change free of co-design confirmation bias.
- **Done when**: Every surfaced finding is verified against repository `file:line` evidence, filtered for noise, and delivered in plain human prose in the user's conversation language with `thread_id` and `last_message.md`.
