---
name: codex-roundtable
description: >-
  Run an evidence-gated three-way roundtable uniting User, Antigravity, and Codex.
  Use to deliberate architecture, bugs, or trade-offs together ("three-way
  roundtable", "拉上 Codex 一起讨论"), spawn a dedicated roundtable Conversation
  ("open a roundtable session", "新开 session 讨论"), or close a deliberation
  into a Resolution Brief.
---

# Three-Way Roundtable (User × Antigravity × Codex)

Facilitate a disciplined three-party deliberation where Antigravity and Codex independently investigate primary evidence, reconcile factual misreads backstage, and present clear trade-offs for the human to decide.

- **Language rule**: Match the user's active conversation language in every user-facing reply, synthesis, decision prompt, and summary.
- **Execution boundary**: Run all Codex CLI turns asynchronously in the background via `run_command` using [codex_run.py](../codex-delegate/scripts/codex_run.py) (`start`, `reply`, `fork`, `adversarial-review`) to avoid the 3-minute synchronous MCP wall. Manage ledger state, dedicated `Conversation` spawning, and resolution artifacts via [roundtable_ctl.py](./scripts/roundtable_ctl.py) (resolve `<skill_dir>` to the directory containing this `SKILL.md`).

## Workflow

### 1. Intake: In-Place vs Dedicated `Conversation`

- **In-place (default)**: Initialize the `Roundtable Ledger` in the current `Conversation` (or recover state after `/compact` via `show`):
  `python3 <skill_dir>/scripts/roundtable_ctl.py init --topic "<topic>"`
- **Dedicated `Conversation`** (when asked to open a separate discussion window):
  `python3 <skill_dir>/scripts/roundtable_ctl.py spawn --topic "<topic>" --question "<core question>" --evidence "<path:line>" --scope "<guardrail>"`
  - `spawn` writes a self-contained `handoff_brief.md`, links `parent_conversation_id`, and opens the dedicated `Conversation` (or prints a ready-to-copy Handoff Prompt on sandbox/offline fallback).
- **Done when**: Ledger is initialized (in-place) or the clickable `[<title>](conversation://<new-id>)` link / fallback handoff block is returned while the parent `Conversation` awaits a settled `Resolution Brief`.

### 2. Turn Triage & Blind Parallel Investigation

- **Answer single-party turns directly**: Respond to single-party clarification questions (terminology, clarifying Antigravity's prior note, or confirming scope) and final resolution sign-offs ("looks good, lock it in" / "没问题，定稿") immediately without calling `codex_run.py`.
- **Check `Codex Thread` rotation**: Before switching major topics or whenever `update` emits `ROTATE_RECOMMENDED` (>= 70% real context occupancy via `--context-tokens`/`--context-window`, or >= 1,000,000 cumulative net input tokens), run:
  `python3 <skill_dir>/scripts/roundtable_ctl.py rotate-check --roundtable-id <id> [--new-topic "<topic>"]`
  When `ROTATE_RECOMMENDED` fires, start a `--fresh` `Codex Thread` (`codex_run.py start --fresh`) seeded solely with the compact Three-Bucket summary from `rotate-check`, then record `--codex-thread-id <new_id> --rotated [--new-topic "<topic>"]` via `update`.
- **Send an unbiased `Neutral Brief`** via `--prompt-file` or stdin on Round 1 (`codex_run.py start --fresh --cwd <repo_root> --prompt-file <brief.md>`) and on **every new mid-session sub-topic** (`reply <thread_id>` or `fork <thread_id>`):
  - State only the user's question, constraints, concise response expectation, and primary file/log pointers without Antigravity's hypothesis or leanings.
  - Explicitly invite Codex to run read-only verification scripts and repository inspections (and scope `git status` to relevant paths on dirty repos).
- **Investigate independently in parallel**: While `codex_run.py` runs in the background (waiting on reactive task wakeup), inspect primary code, configs, and logs directly to form Antigravity's independent view before reading Codex's `last_message.md`.
- **Done when**: Both Antigravity's primary-source findings and `codex_run.py`'s completed output (`thread_id`, token usage, `last_message.md` path) are ready.

### 3. Evidence-Gated `Backstage Cross-Check`

- Proceed straight to Step 4 when peers agree on the facts or diverge solely on normative design values.
- When peers disagree on factual code behavior, math, or runtime feasibility:
  1. **Round 1 (default)**: Send 1 `codex_run.py reply <thread_id>` sharing exact `file:line` citations or read-only command outputs so either peer can verify and retract factual misreads backstage.
  2. **Round 2 (strictly evidence-gated, hard cap 2)**: Run a 2nd and final backstage `reply` **only when Round 1 produced new script measurements or newly discovered code evidence** requiring peer verification. Stop backstage exchange once remaining differences are value trade-offs.
- **Done when**: Factual discrepancies are reconciled against primary evidence in at most 2 backstage rounds.

### 4. Neutral Clerk Synthesis & `Roundtable Ledger` Update

- Update the disk-backed Three-Bucket `Roundtable Ledger` after every substantive turn (pass `codex_run.py`'s `net_in` via `--add-net-input-tokens` and `ctx` via `--context-tokens`/`--context-window` rather than cached billed totals so rotation tracks real context occupancy):
  `python3 <skill_dir>/scripts/roundtable_ctl.py update --roundtable-id <id> --codex-thread-id <tid> --increment-round --add-net-input-tokens <net_in> --add-billed-input-tokens <in> --context-tokens <ctx> --context-window <win> --add-fact "..." --set-claims "..." --add-tradeoff "..." --add-decision "..."`
  *(After `/compact` or a `/btw` promotion, `update`/`resolve` automatically rebinds `$ANTIGRAVITY_CONVERSATION_ID` while preserving old ID aliases; run `roundtable_ctl.py show` first to recover full ledger state in one call.)*
- Deliver an impartial, plain-language clerk synthesis in the user's conversation language:
  1. **Bottom Line First**: State what verified evidence shows in everyday terms, explaining essential technical terms in one sentence on first use.
  2. **Side-by-Side Peer Views**: Present **Antigravity** and **Codex** neutrally, preserving Codex's verbatim core claims/caveats alongside the exact raw output path (`last_message.md`) from `codex_run.py`.
  3. **Provenance-Tagged Recommendations & Minimal Decisions**: Tag every joint design recommendation as `[Grounded: <file:line or measurement>]` or `[Hypothesis: <cheapest check to falsify>]`, then list all open normative trade-offs from the ledger with unambiguous option IDs (e.g., `T1-A/B`, `T2-A/B`).
- **Done when**: `ledger.json` and `ledger.md` reflect the turn's Three Buckets (`Verified Facts`, `Falsifiable Technical Claims`, `Normative Trade-offs` & `Locked Decisions`) with zero project file edits.

### 5. Closing (`Resolution Brief`) & Mandatory `--fresh` Post-Implementation Review

- Confirm every multi-option trade-off is explicitly resolved (do not call `resolve` on an ambiguous one-word reply, and never bundle undiscussed external tasks as roundtable decisions without explicit provenance). Then generate the `Resolution Brief`:
  `python3 <skill_dir>/scripts/roundtable_ctl.py resolve --roundtable-id <id> --summary "..." --decision "..." --rejected "..." --scope "..." --verify "..." [--base <branch>] [--files <untracked_path>] [--standalone]`
  *(Use `--standalone` when a `/btw` side-session was promoted to a main `Conversation` so return links are suppressed without erasing `parent_conversation_id`. If the user revises decisions after closing, run `roundtable_ctl.py reopen --roundtable-id <id>` and re-run `resolve --replace-decisions` so `resolution_brief.md` stays synchronized.)*
- Present `resolution_brief.md` (plus the clickable `[Return to Parent Conversation](conversation://<parent-id>)` link and execution command when `parent_conversation_id` is set and not `--standalone`), then **stop in that turn** and wait for a separate explicit execution trigger (`/implement` or "开始执行").
- After authorized implementation completes, audit the diff in a **mandatory brand-new `--fresh` `Codex Thread`** (memories disabled by default) checked against the `Resolution Brief`:
  `python3 <skill_dir>/../codex-delegate/scripts/codex_run.py adversarial-review --fresh --spec <resolution_brief.md> --base <branch> --cwd <repo_root>`
  Use a fresh thread rather than the co-design `Codex Thread` so co-author confirmation bias cannot mask gaps or regressions (append `--files <path>` if targets are untracked in Git).
- **Done when**: `resolution_brief.md` is persisted on disk and, following authorized implementation, `--fresh` adversarial review against `resolution_brief.md` passes cleanly.

## Guardrails

- **Read-only deliberation**: Keep project files, git branches, and compute queues untouched throughout deliberation until `resolve` completes and the user issues a separate explicit execution command.
- **Anti-sycophancy**: Hold an independent position unless refuted by concrete code, math, or runtime measurements—require primary evidence before changing a technical conclusion or proposing a hybrid design.
