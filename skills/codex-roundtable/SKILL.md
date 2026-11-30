---
name: codex-roundtable
description: >-
  Three-way technical roundtable uniting User, Antigravity, and Codex with blind
  Neutral Briefs, evidence-gated Backstage Cross-Checks, persistent Three-Bucket
  Roundtable Ledgers, and dedicated Conversation spawning. Use when the user asks
  to deliberate architecture, bugs, or trade-offs together with Codex
  ("three-way roundtable", "discuss together with Codex", "我们三个人讨论",
  "拉上 Codex 一起讨论", "三人圆桌"), open a dedicated discussion window
  ("open a dedicated session with Codex", "新开一个 session 和 Codex 讨论"),
  or close a roundtable into a Resolution Brief.
---

# Three-Way Roundtable (User × Antigravity × Codex)

Facilitate a disciplined three-party deliberation where Antigravity and Codex independently investigate primary evidence, reconcile factual misreads backstage, and present clear trade-offs for the human to decide.

- **Language rule**: Match the user's active conversation language in every user-facing reply, synthesis, decision prompt, and summary (e.g., Chinese when the user writes in Chinese, English when in English).
- **Execution boundary**: Run all Codex CLI turns asynchronously in the background via `run_command` using [codex_run.py](../codex-delegate/scripts/codex_run.py) (`start`, `reply`, `fork`, `adversarial-review`) so deep reasoning and verification scripts never hit the 3-minute synchronous MCP wall. Manage ledger state, session spawning, and resolution artifacts via [roundtable_ctl.py](./scripts/roundtable_ctl.py) (resolve `<skill_dir>` to the directory containing this `SKILL.md`).

## Workflow

### 1. Intake: In-Place vs Dedicated `Conversation`

- **In-place (default)**: Initialize the `Roundtable Ledger` in the current `Conversation` (or recover state after `/compact` via `show`):
  `python3 <skill_dir>/scripts/roundtable_ctl.py init --topic "<topic>"`
- **Dedicated `Conversation`** (when asked to open a separate discussion session/window):
  `python3 <skill_dir>/scripts/roundtable_ctl.py spawn --topic "<topic>" --question "<core question>" --evidence "<path:line>" --scope "<guardrail>"`
  - `spawn` writes a self-contained `handoff_brief.md`, records `parent_conversation_id` (`$ANTIGRAVITY_CONVERSATION_ID`), and calls `ConversationService/CreateConversation` (`Connect-Protocol-Version: 1`, CSRF header, inherited `$ANTIGRAVITY_PROJECT_ID`, `model: "pro"`).
  - If the terminal sandbox blocks localhost HTTP (`403` / connection refused), rerun only `roundtable_ctl.py spawn` outside the sandbox, or give the user the ready-to-copy Handoff Prompt + `handoff_brief.md` path emitted in fallback mode.
- **Done when**: Ledger is initialized (in-place) or the clickable `[<title>](conversation://<new-id>)` link / fallback handoff block is returned while the parent `Conversation` stays idle awaiting a settled `Resolution Brief`.

### 2. Turn Triage & Blind Parallel Investigation

- **Skip redundant Codex calls**: Answer single-party clarification questions (terminology explanations, clarifying Antigravity's own prior note, or confirming user scope before framing) and final resolution sign-offs ("looks good, lock it in" / "没问题，定稿") directly without invoking `codex_run.py`.
- **Check `Codex Thread` rotation**: Before switching major topics or whenever `update` emits `ROTATE_RECOMMENDED` (>= 1,000,000 cumulative input tokens), run:
  `python3 <skill_dir>/scripts/roundtable_ctl.py rotate-check --roundtable-id <id> [--new-topic "<topic>"]`
  When `ROTATE_RECOMMENDED` fires, start a `--fresh` `Codex Thread` (`codex_run.py start`) seeded solely with the compact Three-Bucket summary from `rotate-check`, then record `--codex-thread-id <new_id> --rotated` via `update`.
- **Send an unbiased `Neutral Brief`** on Round 1 (`codex_run.py start --cwd <repo_root> --prompt-file <brief.txt>`) and on **every new mid-session sub-topic** (`reply <thread_id>` or `fork <thread_id>`):
  - State only the user's question, constraints, and primary file/log pointers—omit Antigravity's hypothesis, leanings, or target conclusion.
  - Explicitly permit Codex to run read-only verification scripts and repository inspections (never impose defensive "no-script" bans).
- **Investigate independently in parallel**: While `codex_run.py` runs in the background (wait on reactive task wakeup rather than polling), inspect the primary code, configs, and logs directly to form Antigravity's own evidence-backed view.
- **Done when**: Both Antigravity's independent primary-source findings and `codex_run.py`'s completed output (`thread_id`, token usage, `last_message.md` path) are ready.

### 3. Evidence-Gated `Backstage Cross-Check`

- Proceed straight to Step 4 when peers agree on the facts or diverge solely on normative design values.
- When peers disagree on factual code behavior, math, or runtime feasibility:
  1. **Round 1 (default)**: Send 1 `codex_run.py reply <thread_id>` sharing exact `file:line` citations or read-only command outputs so either peer can verify and retract factual misreads before surfacing options to the user.
  2. **Round 2 (strictly evidence-gated, hard cap 2)**: Run a 2nd and final backstage `reply` **only when Round 1 produced new script measurements or newly discovered code evidence** requiring peer verification. Stop backstage exchange immediately once remaining differences are value trade-offs.
- **Done when**: Factual discrepancies are checked against primary evidence in at most 2 backstage rounds.

### 4. Neutral Clerk Synthesis & `Roundtable Ledger` Update

- Update the disk-backed Three-Bucket `Roundtable Ledger` after every substantive turn:
  `python3 <skill_dir>/scripts/roundtable_ctl.py update --roundtable-id <id> --codex-thread-id <tid> --increment-round --add-input-tokens <n> --add-fact "..." --set-claims "..." --add-tradeoff "..." --add-decision "..."`
  *(After any context compaction `/compact`, run `roundtable_ctl.py show` first to recover full ledger state in one call.)*
- Deliver an impartial, plain-language clerk synthesis in the user's conversation language:
  1. **Bottom Line First**: State what verified evidence shows in everyday terms, explaining essential technical terms in one sentence on first use.
  2. **Side-by-Side Peer Views**: Present **Antigravity** and **Codex** neutrally without moderator self-preference, preserving Codex's verbatim core claims/caveats alongside the exact raw output path (`last_message.md`) from `codex_run.py`.
  3. **Provenance-Tagged Recommendations & Minimal Decisions**: Tag every joint design recommendation as either `[Grounded: <file:line or measurement>]` or `[Hypothesis: <cheapest check to falsify>]`, then list only the genuine normative trade-offs requiring the user's decision.
- **Done when**: `ledger.json` and `ledger.md` reflect the turn's Three Buckets (`Verified Facts`, `Falsifiable Technical Claims`, `Normative Trade-offs` & `Locked Decisions`) and the synthesis is presented with zero project file edits.

### 5. Closing (`Resolution Brief`) & Mandatory `--fresh` Post-Implementation Review

- Once open items are settled, generate the `Resolution Brief`:
  `python3 <skill_dir>/scripts/roundtable_ctl.py resolve --roundtable-id <id> --decision "..." --rejected "..." --scope "..." --verify "..."`
- Present the `resolution_brief.md` path—and when `parent_conversation_id` is set, the clickable `[Return to Parent Conversation](conversation://<parent-id>)` link plus the ready-to-paste execution command—then **stop in that turn** and wait for a separate explicit execution trigger (such as `/implement` or "开始执行") before editing code or submitting compute jobs.
- After authorized implementation completes, verify the diff in a **mandatory brand-new `--fresh` `Codex Thread`** checked against the `Resolution Brief`:
  `python3 <skill_dir>/../codex-delegate/scripts/codex_run.py adversarial-review --fresh --spec <resolution_brief.md> --cwd <repo_root>`
  Never reuse the co-design `Codex Thread` for post-implementation review so co-author confirmation bias cannot mask gaps or regressions.
- **Done when**: `resolution_brief.md` is persisted on disk and, following authorized implementation, `--fresh` adversarial review against `resolution_brief.md` passes cleanly.

## Guardrails

- **Read-only deliberation**: Hold project files, git branches, and compute queues untouched throughout deliberation until `resolve` completes and the user issues a separate explicit execution command.
- **Anti-sycophancy**: Maintain an independent position unless refuted by concrete code, math, or runtime measurements—refuse polite right-to-wrong flips and unverified hybrid mashups that split the difference without evidence.
