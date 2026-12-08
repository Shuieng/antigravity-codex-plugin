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

Run Codex asynchronously via [codex_run.py](../codex-delegate/scripts/codex_run.py) (`run_command`, not sync MCP) and manage state via [roundtable_ctl.py](./scripts/roundtable_ctl.py) (run `--help` on either script for flags, rotation thresholds, and recovery options).

- **Language & terminology**: Match the user's active conversation language across every `Neutral Brief`, `Roundtable Ledger`, `Resolution Brief`, and user reply; anchor domain terms to repository specs.
- **Guardrails**: Keep deliberation strictly read-only (no repo edits, branch changes, or compute jobs until `resolve` completes and the user gives a separate execution command). Hold an independent anti-sycophancy stance—require primary code, math, or runtime evidence before revising a technical conclusion.

## Workflow

1. **Intake**: Default to in-place `roundtable_ctl.py init`; use `spawn` only when asked for a dedicated `Conversation`, or switch to [codex-delegate](../codex-delegate/SKILL.md) for a fast one-shot second opinion. After `/compact`, recover state with `show`.
2. **Triage & blind parallel investigation**:
   - Answer single-party clarification questions and final sign-offs directly without calling `codex_run.py`.
   - Before major topic shifts or when `update` emits `ROTATE_RECOMMENDED` (≥70% context or ≥1,000,000 net tokens), run `rotate-check`, launch `codex_run.py start --fresh` seeded with its summary, and record `--rotated`.
   - Scale scope: inspect 1–2 files directly; for broad (≥3 module) topics, split into 2–3 non-overlapping sub-questions—run concurrent read-only `research` subagents (8–12 tool steps, cancel stalled stragglers; use `browser`/host search for live web) alongside a single `Codex Thread`.
   - Send an unbiased `Neutral Brief` (`start --fresh` on Round 1; `reply`/`fork` on new sub-topics) containing only the question, constraints, and primary pointers without Antigravity's hypothesis or meta-routing phrases. Instruct Codex as the peer: match user language, cite `file:line`/command outputs, report gaps instead of looping, invite read-only verification scripts, and do not invoke `agy`, `antigravity`, or nested `codex` CLIs. Form Antigravity's independent view before reading `last_message.md`.
3. **Gap fill & `Backstage Cross-Check`**: Run at most 1 targeted gap-fill pass to turn cheaply verifiable shared unknowns into `[Grounded: ...]` facts. If peers disagree on facts/code/runtime behavior, run 1 backstage `reply` with primary citations; allow a 2nd and final round strictly when Round 1 produced new measurements or newly discovered code evidence. Stop once remaining differences are value trade-offs.
4. **Ledger update & plain-language synthesis**: Persist Three-Bucket updates via `roundtable_ctl.py update` tagging ledger items `[Grounded: <evidence>]` or `[Hypothesis: <check>]`. Keep `[Grounded: ...]` / `[Hypothesis: ...]` and Three-Bucket headers backstage in `ledger.md`—speak to the user in natural prose (bottom line first, brief plain explanation of necessary terms, 3 headings: what we verified / where we differ & why / clear `Option A / Option B` choices with concrete consequences, linking `last_message.md` and `ledger.md`).
5. **Close & fresh post-implementation audit**: Only run `resolve` once every multi-option trade-off is explicitly settled; present `resolution_brief.md` (and parent link if spawned), then **stop and wait** for a separate execution trigger. After authorized implementation, audit in a brand-new `--fresh` `Codex Thread`:
   `python3 <skill_dir>/../codex-delegate/scripts/codex_run.py adversarial-review --fresh --spec <resolution_brief.md> --base <branch> --cwd <repo_root>` (add `--files <path>` for untracked targets).
