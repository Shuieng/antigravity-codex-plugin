---
name: codex-roundtable
description: >-
  Run an evidence-gated three-way roundtable uniting User, Antigravity, and Codex.
  Use for multi-turn architecture, bug, or trade-off decisions ("three-way
  roundtable", "拉上 Codex 一起讨论", "一起商量权衡"), spawning a dedicated
  roundtable Conversation ("open a roundtable session", "新开 session 讨论"), or
  closing a deliberation into a Resolution Brief.
---

# Three-Way Roundtable (User × Antigravity × Codex)

Facilitate a disciplined three-party deliberation where Antigravity and Codex independently investigate primary evidence, reconcile factual misreads backstage, and present clear trade-offs for the human to decide.

- **Language & terminology rule**: Match the user's active conversation language end-to-end across every `Neutral Brief`, `Roundtable Ledger` entry, `Resolution Brief`, and user-facing reply (avoid drafting backstage briefs or ledgers in English when the user speaks another language). Anchor domain terms to the repository's approved specs and docs rather than coining makeshift metaphors, management buzzwords, or telegraphic shorthand.
- **Execution boundary**: Run all Codex CLI turns asynchronously in the background via `run_command` using [codex_run.py](../codex-delegate/scripts/codex_run.py) (`start`, `reply`, `fork`, `adversarial-review`) to avoid the 3-minute synchronous MCP wall. Manage ledger state, dedicated `Conversation` spawning, and resolution artifacts via [roundtable_ctl.py](./scripts/roundtable_ctl.py) (resolve `<skill_dir>` to the directory containing this `SKILL.md`).

## Workflow

### 1. Intake: In-Place vs Dedicated `Conversation`

- **In-place (default)**: Initialize the `Roundtable Ledger` in the current `Conversation` (auto-detecting Chinese/English templates from topic/content or explicit `--lang zh|en`, and recording `--question` / `--scope` / `--verify` so thread rotations preserve hard guardrails; recover state after `/compact` via `show`):
  `python3 <skill_dir>/scripts/roundtable_ctl.py init --topic "<topic>" [--question "<core question>"] [--scope "<guardrail>"]`
- **Lightweight second-opinion shortcut**: If the user only needs a fast one-shot sanity check or defect hunt without multi-turn trade-off decisions, use [codex-delegate](../codex-delegate/SKILL.md) instead of opening a full roundtable ledger.
- **Dedicated `Conversation`** (when asked to open a separate discussion window):
  `python3 <skill_dir>/scripts/roundtable_ctl.py spawn --topic "<topic>" --question "<core question>" --evidence "<path:line>" --scope "<guardrail>"`
  - `spawn` writes a self-contained `handoff_brief.md`, links `parent_conversation_id`, and opens the dedicated `Conversation` (or prints a ready-to-copy Handoff Prompt on sandbox/offline fallback).
- **Done when**: Ledger is initialized (in-place) or the clickable `[<title>](conversation://<new-id>)` link / fallback handoff block is returned while the parent `Conversation` awaits a settled `Resolution Brief`.

### 2. Turn Triage & Blind Parallel Investigation

- **Answer single-party turns directly**: Respond to single-party clarification questions (terminology, clarifying Antigravity's prior note, or confirming scope) and final resolution sign-offs ("looks good, lock it in" / "没问题，定稿") immediately without calling `codex_run.py`.
- **Check `Codex Thread` rotation**: Before switching major topics or whenever `update` emits `ROTATE_RECOMMENDED` (>= 70% real context occupancy via `--context-tokens`/`--context-window`, or >= 1,000,000 cumulative net input tokens), run:
  `python3 <skill_dir>/scripts/roundtable_ctl.py rotate-check --roundtable-id <id> [--new-topic "<topic>"]`
  When `ROTATE_RECOMMENDED` fires, start a `--fresh` `Codex Thread` (`codex_run.py start --fresh`) seeded solely with the compact Three-Bucket summary from `rotate-check`, then record `--codex-thread-id <new_id> --rotated [--new-topic "<topic>"]` via `update`.
- **Scale investigation by complexity**:
  - **Localized scope** (1–2 files or a single mechanism): inspect primary files directly in the host `Conversation` alongside a single `Codex Thread`.
  - **Broad or cross-module scope** (>= 3 subsystems/modules, repository-wide root-cause hunts, or external ecosystem trade-offs): decompose into **2–3 non-overlapping sub-questions** (high-thinking model cap):
    - **Antigravity tracks**: spawn concurrent read-only `research` subagents for local codebase/log tracks (host `research` subagents have no network access, so route live web or authenticated pages to `browser` subagents or host search tools; execute tracks directly if subagent tools are unavailable). Give each subagent a distinct scope, primary-source grounding (`file:line` or raw outputs rather than summaries), and a budget of **8–12 tool steps**—returning partial verified findings plus remaining gaps on budget exhaustion rather than looping, and cancelling stalled straggler tracks once peer tracks complete. For external ecosystem questions, attach only objective primary specs/API facts and URLs (zero conclusions) to the `Neutral Brief`.
    - **Codex track**: keep a single `Codex Thread` (avoid nested subagent fan-out inside `codex exec`), framing the `Neutral Brief` around the same 2–3 non-overlapping sub-questions with bounded exploration and explicit gap reporting.
- **Send an unbiased `Neutral Brief`** in the user's conversation language via `--prompt-file` or stdin on Round 1 (`codex_run.py start --fresh --cwd <repo_root> --prompt-file <brief.md>`) and on **every new mid-session sub-topic** (`reply <thread_id>` or `fork <thread_id>`):
  - Restate only the core question (or the 2–3 non-overlapping sub-questions on broad topics), constraints, and primary file/log/spec pointers without Antigravity's hypothesis or leanings, stripping meta-routing phrases (such as *"discuss with Codex and Antigravity"*).
  - Include a single-party role header telling Codex it is already answering as the Codex peer in this roundtable: match the user's language and established repository terminology, ground every claim in primary `file:line` or command outputs, report remaining evidence gaps explicitly rather than looping (the foreground host owns plain-language human synthesis per ADR-0003), and do not invoke `agy`, `antigravity`, or nested `codex` CLIs.
  - Explicitly invite Codex to run read-only verification scripts and repository inspections (and scope `git status` to relevant paths on dirty repos).
- **Investigate independently in parallel**: While `codex_run.py` runs in the background (waiting on reactive task wakeup), complete Antigravity's direct or subagent primary-source tracks to form an independent view before reading Codex's `last_message.md`.
- **Done when**: Both Antigravity's primary-source findings (including any remaining sub-track gaps) and `codex_run.py`'s completed output (`thread_id`, token usage, `last_message.md` path) are ready.

### 3. Gap Fill & Evidence-Gated `Backstage Cross-Check`

- **One-pass gap fill for shared blind spots**: Before presenting options—even when peers do not contradict each other—inspect returned gaps and `[Hypothesis: <cheapest check to falsify>]` claims; if an important codebase or runtime gap can be settled cheaply via a read-only file check or command, run **at most 1 targeted gap-fill pass** so verifiable unknowns become `[Grounded: ...]` facts.
- Proceed straight to Step 4 once material gaps are closed and peers agree on the facts or diverge solely on normative design values.
- When peers disagree on factual code behavior, math, or runtime feasibility:
  1. **Round 1 (default)**: Send 1 `codex_run.py reply <thread_id>` sharing exact `file:line` citations or read-only command outputs (including any gap-fill evidence) so either peer can verify and retract factual misreads backstage.
  2. **Round 2 (strictly evidence-gated, hard cap 2)**: Run a 2nd and final backstage `reply` **only when Round 1 produced new script measurements or newly discovered code evidence** requiring peer verification. Stop backstage exchange once remaining differences are value trade-offs.
- **Done when**: Cheaply verifiable shared blind spots are closed (<= 1 gap-fill pass) and factual discrepancies are reconciled against primary evidence in at most 2 backstage rounds.

### 4. Plain-Language Human Synthesis & `Roundtable Ledger` Update

- Update the disk-backed Three-Bucket `Roundtable Ledger` in the user's conversation language after every substantive turn, tagging ledger facts, claims, and recommendations as `[Grounded: <file:line or measurement>]` or `[Hypothesis: <cheapest check to falsify>]` (pass `codex_run.py`'s `net_in` via `--add-net-input-tokens` and `ctx` via `--context-tokens`/`--context-window` rather than cached billed totals so rotation tracks real context occupancy):
  `python3 <skill_dir>/scripts/roundtable_ctl.py update --roundtable-id <id> --codex-thread-id <tid> --increment-round --add-net-input-tokens <net_in> --add-billed-input-tokens <in> --context-tokens <ctx> --context-window <win> --add-fact "..." --set-claims "..." --add-tradeoff "..." --add-decision "..."`
  *(After `/compact` or a `/btw` promotion, `update`/`resolve` automatically rebinds `$ANTIGRAVITY_CONVERSATION_ID` while preserving old ID aliases; run `roundtable_ctl.py show` first to recover full ledger state in one call.)*
- Keep `[Grounded: ...]`, `[Hypothesis: ...]`, and Three-Bucket schema labels (`Verified Facts`, `Falsifiable Technical Claims`, `Normative Trade-offs`) backstage in `ledger.json` / `ledger.md` and `resolution_brief.md`—translate both peers' findings into natural, everyday human prose for the user:
  1. **Bottom Line First**: State what verified evidence means for the user's goal in everyday cause-and-effect language. Explain any necessary domain or statistical shorthand (e.g., confidence intervals crossing zero, baseline MSE, counterfactual splits) in half a plain sentence on first mention, and link `last_message.md` plus `ledger.md` for full raw detail.
  2. **Linear Conversational Flow**: Organize in readable paragraphs and short bullets around three natural headings in the user's language (**1. What we verified / 我们查实了什么**, **2. Where we differ & why / 我俩哪里想得不一样**, **3. Options for your decision / 需要你拍板的选项**) rather than dense formula-stuffed side-by-side tables or literal philosophy-of-science jargon.
  3. **Clear Decision Options**: Present only genuine open trade-offs from the ledger in plain terms with unambiguous option labels (e.g., `Option A / Option B` or `选项 A / 选项 B`) and concrete engineering consequences.
- **Done when**: `ledger.json` and `ledger.md` record the turn's provenance-tagged Three Buckets (`Verified Facts`, `Falsifiable Technical Claims`, `Normative Trade-offs` & `Locked Decisions`) with zero project file edits, and the user-facing reply reads naturally without raw protocol tags or telegraphic shorthand.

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
