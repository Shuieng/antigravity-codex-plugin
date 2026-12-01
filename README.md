<p align="center">
  <img src="assets/logo.svg" alt="codex-delegate logo" width="96" height="96">
</p>

<h1 align="center">codex-delegate</h1>

<p align="center">
  <strong>Zero-dependency Antigravity plugin for asynchronous Codex CLI delegation, isolated Git worktree mutations, spec-grounded adversarial reviews, and evidence-gated three-way roundtables—without synchronous 3-minute MCP timeouts.</strong>
</p>

<p align="center">
  English | <a href="README.zh-CN.md">简体中文</a>
</p>

---

## Why `codex-delegate`?

Running OpenAI Codex inside an interactive host environment exposes two structural bottlenecks—an infrastructure timeout wall and multi-agent deliberation failure modes:

1. **Breaking the 3-Minute Synchronous MCP Wall**:
   - External MCP tool calls enforce a hard **3-minute synchronous timeout**, abruptly killing `high`/`xhigh` architectural audits, deep debugging runs, and multi-turn `Codex Thread` investigations while streaming noisy raw events into the host `Conversation`.
   - `codex-delegate` replaces synchronous MCP execution with a zero-dependency background CLI runner (`codex_run.py`). Runs execute in dedicated process groups (`start_new_session`) with **no artificial default timeout**, persist raw JSONL streams and stderr logs in `~/.cache/codex-delegate/`, and wake the `Conversation` reactively with a compact output envelope (inline when $\le$ 8 KB; structured head/tail preview + `last_message.md` path when larger).
2. **Fixing Multi-Agent Roundtable Failure Modes (`codex-roundtable`)**:
   - Unstructured multi-turn AI debates suffer from mid-session prompt anchoring, defensive "no-script" gags used to dodge timeouts, sycophantic right-to-wrong flips, moderator self-preference bias, context-compaction amnesia, fragile manual HTTP session creation, and co-author confirmation bias during code review.
   - `codex-roundtable` enforces an evidence-gated deliberation protocol backed by `roundtable_ctl.py`:
     - **Blind Parallel `Neutral Brief`s**: Opening questions and every new mid-session sub-topic are framed without steering or hypotheses while Codex is explicitly free to run read-only verification scripts.
     - **Evidence-Gated `Backstage Cross-Check`**: Factual discrepancies are vetted backstage in **1 round by default** (hard-capped at **2 rounds** strictly when Round 1 produces new script measurements or newly discovered code evidence).
     - **Anti-Sycophancy & Neutral Clerk Synthesis**: Responses adapt to the user's conversation language, preserve Codex's core claims alongside raw `last_message.md` paths, and tag every joint recommendation as `[Grounded: <file:line or measurement>]` or `[Hypothesis: <cheapest check to falsify>]`.
     - **Three-Bucket `Roundtable Ledger` & Thread Rotation**: Persists `Verified Facts`, `Falsifiable Technical Claims`, and `Normative Trade-offs & Locked Decisions` on disk so `/compact` never causes amnesia, and rotates `Codex Thread`s cleanly across major topic shifts or ~1M input tokens.
     - **Dedicated `Conversation` Spawner & `Resolution Brief` Return Path**: Spawns dedicated roundtable sessions via `ConversationService` (with automatic copy-paste handoff fallback) and emits a settled `Resolution Brief` with a clickable `conversation://` return link.
     - **Mandatory `--fresh` Post-Implementation Review**: Audits implementation diffs in a brand-new `Codex Thread` against the `Resolution Brief` so co-design confirmation bias cannot hide gaps or regressions.

---

## Architecture & Features

```mermaid
flowchart LR
    subgraph Host["Antigravity Host Conversation"]
        Rule["rules/AGENTS.md (<= 3-line Router)"]
        DelSkill["Skill: codex-delegate"]
        RtSkill["Skill: codex-roundtable"]
    end

    subgraph Runner["Asynchronous CLI Companion (Python Stdlib)"]
        CRun["codex_run.py (Process Group + Stdin Pipe)"]
        RCtl["roundtable_ctl.py (Ledger + Spawner)"]
    end

    subgraph Storage["External Cache (~/.cache/codex-delegate)"]
        RunCache["runs/<run_id>/ (meta.json, events.jsonl, last_message.md)"]
        WT["Isolated Git Worktrees (--write default)"]
        Ledger["roundtables/<id>/ (ledger.json, handoff_brief.md, resolution_brief.md)"]
    end

    Codex["Local Codex CLI (@openai/codex)"]
    ConvRPC["ConversationService (Dedicated Session)"]

    Rule --> DelSkill & RtSkill
    DelSkill --> CRun
    RtSkill --> CRun & RCtl
    CRun -->|"read-only default / worktree write"| Codex
    CRun --> RunCache & WT
    RCtl --> Ledger
    RCtl -. "CreateConversation / fallback" .-> ConvRPC
```

### Packaged Components

| Component | Path | Purpose |
| :--- | :--- | :--- |
| **Plugin Manifest** | `plugin.json` | Registers `codex-delegate` (`customization://codex-delegate`) with bilingual trigger skills and suggested prompts. |
| **Routing Rule** | `rules/AGENTS.md` | Ultra-thin ($\le$ 3 non-empty lines, zero frontmatter) rule steering Codex tasks away from 3-minute synchronous MCP tools. |
| **Delegation Skill & Runner** | `skills/codex-delegate/` | Model-invoked skill + `scripts/codex_run.py` for async `Codex Thread` lifecycle, isolated worktree edits, and diff reviews. |
| **Roundtable Skill & Controller** | `skills/codex-roundtable/` | Model-invoked skill + `scripts/roundtable_ctl.py` for Three-Bucket `Roundtable Ledger` state, session spawning, and `Resolution Brief`s. |

---

## Prerequisites

- **OpenAI Codex CLI** (`@openai/codex`) installed and authenticated (`codex --version`).
  - `codex_run.py` resolves the executable in strict priority order: `$CODEX_BIN` $\rightarrow$ `~/.local/bin/codex` (preserving local proxy wrappers such as `clash-proxy.env` when present) $\rightarrow$ newest version-managed NVM `@openai/codex` binary $\rightarrow$ system `PATH`.
- **Python 3.9+** (uses Python's standard library exclusively—zero `pip` runtime dependencies).
- **Git** (required for repository context, `review` / `adversarial-review`, and isolated worktree `--write` runs).

---

## Quick Install & Rollback

### Option A: One-Command Install from GitHub (`agy` CLI)

```bash
agy plugin install https://github.com/yss-off/antigravity-codex-plugin
```

### Option B: Clean Runtime Copy & Standalone Skill Backup (`install_local.sh`)

Use `install_local.sh` if you want only runtime assets copied into `~/.gemini/config/plugins/codex-delegate` (no `.git`, `tests`, or `docs`), automatic backup/restore of pre-existing standalone `codex-roundtable` / `codex-delegate` skills, or symlink-based live plugin development:

```bash
git clone https://github.com/yss-off/antigravity-codex-plugin.git
cd antigravity-codex-plugin

# Recommended (default): copy standalone runtime assets into ~/.gemini/config/plugins/codex-delegate
# Works across both Antigravity App/IDE and `agy` CLI, and stays intact even if this clone moves or is deleted
./scripts/install_local.sh install

# Developer live-edit mode: symlink runtime assets directly to this checkout
./scripts/install_local.sh install --link

# Inspect install mode (copy vs link), runtime assets, and backup status (human-readable or --json)
./scripts/install_local.sh status
./scripts/install_local.sh status --json
```

Once installed, verify the plugin inside Antigravity at `customization://codex-delegate`, and check local Codex CLI readiness:

```bash
python3 ~/.gemini/config/plugins/codex-delegate/skills/codex-delegate/scripts/codex_run.py status
```

### Clean Uninstall & Automatic Standalone Skill Restore

```bash
# If installed via install_local.sh (removes ~/.gemini/config/plugins/codex-delegate and restores
# any backed-up standalone codex-roundtable / codex-delegate skills from ~/.cache/codex-delegate/backup/):
./scripts/install_local.sh uninstall

# If installed directly via `agy plugin install`:
agy plugin uninstall codex-delegate
```

> [!TIP]
> Custom paths are supported via `GEMINI_CONFIG_DIR` (defaults to `$HOME/.gemini/config`) and `CODEX_DELEGATE_CACHE_DIR` (defaults to `${XDG_CACHE_HOME:-$HOME/.cache}/codex-delegate`). Default `install` copies only runtime assets (`plugin.json`, `README.md`, `assets`, `rules`, `skills`) with `__pycache__` stripped—`.git`, `tests`, `docs`, `scripts`, and `.scratch` never pollute the Antigravity plugins directory, and `agy plugin list` discovers all bundled skills and rules cleanly.

---

## CLI Subcommands

### 1. Delegation Runner (`skills/codex-delegate/scripts/codex_run.py`)

| Subcommand | Default Sandbox | Description |
| :--- | :--- | :--- |
| `status` | Read-only probe | Inspect launcher resolution, live proxy TCP reachability (`proxy_url`, `proxy_reachable`), `codex --version`, config defaults, and cache root. |
| `start` | `read-only` | Start a new `Codex Thread` via `--prompt-file` or `stdin` (`-`); supports `--fresh`, `--write` (isolated worktree), and `--in-place`. |
| `reply` | `read-only` | Resume an existing `Codex Thread` (`<thread_id>` or `--last`), automatically inspecting active thread worktrees with enforced sandboxing. |
| `fork` | `read-only` | Branch an existing `Codex Thread` (`<thread_id>`) into a new independent `Codex Thread` (`--write` creates a fresh isolated worktree by default). |
| `review` | `read-only` | Run grounded bug and regression review (`--uncommitted`, `--base <branch>`, `--commit <sha>`, or custom focus via `stdin`/`--prompt-file`). |
| `adversarial-review` | `read-only` (`--fresh`) | Run skeptical architecture, rollback, and edge-case review with `file:line` citations and optional `--spec <path>` checking. |
| `cancel` | Process-group signal | Terminate an active background `<run_id>` across its entire child process group (`SIGTERM` $\rightarrow$ `SIGKILL`) and mark `meta.json` cancelled. |
| `cleanup` | Worktree maintenance | Remove delegated temporary Git worktrees cleanly by `<run_id>` or `--all` without touching your primary checkout. |

```bash
RUNNER="skills/codex-delegate/scripts/codex_run.py"

# Preflight readiness check
python3 "$RUNNER" status

# Deep read-only architectural audit (unbounded background duration)
python3 "$RUNNER" start --cwd . --reasoning-effort xhigh --prompt-file brief.md

# Continue or fork a Codex Thread via stdin (no shell-string escaping hazards)
python3 "$RUNNER" reply <thread_id> - <<'EOF'
Verify edge cases in error recovery.
EOF
python3 "$RUNNER" fork <thread_id> - <<'EOF'
Explore a lock-free alternative.
EOF

# Authorized write delegation inside an isolated Git worktree (main branch stays clean)
python3 "$RUNNER" start --cwd . --write --prompt-file task.md

# Standard diff review and fresh post-implementation adversarial review against a spec
python3 "$RUNNER" review --cwd . --uncommitted
python3 "$RUNNER" adversarial-review --fresh --cwd . --spec resolution_brief.md --base main

# Cancel a running delegation or clean up temporary delegated worktrees
python3 "$RUNNER" cancel <run_id>
python3 "$RUNNER" cleanup --all
```

### 2. Roundtable Controller (`skills/codex-roundtable/scripts/roundtable_ctl.py`)

| Subcommand | Description |
| :--- | :--- |
| `init` | Initialize a new Three-Bucket `Roundtable Ledger` (`ledger.json` + `ledger.md`) for in-place deliberation. |
| `show` | Recover compact `Roundtable Ledger` state in a single call (ideal after `/compact` context compaction). |
| `update` | Record `Codex Thread` IDs, token watermarks, and updates to `Verified Facts`, `Falsifiable Technical Claims`, and `Normative Trade-offs & Locked Decisions`. |
| `rotate-check` | Evaluate whether major topic shift or $\ge$ 1,000,000 input tokens warrants rotating to a `--fresh` `Codex Thread` with a compact seed summary. |
| `spawn` | Emit `handoff_brief.md` and create a dedicated roundtable `Conversation` via `ConversationService` (falling back to a ready-to-paste prompt if offline). |
| `resolve` | Lock final decisions into `resolution_brief.md`, emit a clickable `conversation://<parent-id>` return link, and print the `--fresh` review verification command. |

```bash
RT_CTL="skills/codex-roundtable/scripts/roundtable_ctl.py"

# Start an in-place roundtable or spawn a dedicated roundtable Conversation
python3 "$RT_CTL" init --topic "Worktree isolation contract"
python3 "$RT_CTL" spawn --topic "Worktree isolation contract" --question "Compare managed git worktrees vs in-place mutations"

# Update Three-Bucket ledger state and check thread rotation
python3 "$RT_CTL" update --roundtable-id <id> --codex-thread-id <tid> --increment-round --add-input-tokens 42000 --add-fact "codex_run.py uses start_new_session=True"
python3 "$RT_CTL" rotate-check --roundtable-id <id>

# Conclude deliberation into a settled Resolution Brief
python3 "$RT_CTL" resolve --roundtable-id <id> --decision "Default --write to isolated Git worktrees" --verify "python3 -m pytest -v"
```

---

## Safety Guardrails

- **Read-Only Default Across Exploratory Commands**: `start`, `reply`, `fork`, `review`, and `adversarial-review` explicitly force `read-only` sandboxing on every invocation regardless of local `~/.codex/config.toml` defaults. Overriding `sandbox_mode`, `sandbox_permissions`, `approval_policy`, or `dangerously_bypass*` via `-c/--config` is rejected, `--add-dir` requires `--write`, and `--dangerously-bypass-approvals-and-sandbox` is never exposed.
- **Isolated `--write` Worktree Mutations by Default**: Passing `--write` executes mutations inside an isolated temporary Git worktree recorded in `meta.json` so changes can be inspected and diff-reviewed before touching your working checkout. Requesting `--write` inside a non-Git directory fails fast unless `--in-place` is explicitly passed.
- **Stdin/File Prompt Transport**: Prompts are delivered exclusively over `stdin` or `--prompt-file` rather than inline shell strings, preventing shell-escaping corruption on multi-line code blocks, quotes, backticks, and LaTeX math.
- **Process-Group Lifecycle Hygiene**: Child `codex` processes run in isolated sessions (`start_new_session=True`), ensuring `cancel` or `SIGINT`/`SIGTERM` reaps the entire process tree without background quota leaks.
- **Fresh-Thread Post-Implementation Review**: Concluding a roundtable requires verifying subsequent code changes in a brand-new `--fresh` `Codex Thread` (`adversarial-review --fresh --spec <resolution_brief.md> --base <branch>`), eliminating co-author confirmation bias.

---

## Domain Glossary & Architecture Decision Records

- **[GLOSSARY.md](GLOSSARY.md)**: Canonical definitions for the project's six Ubiquitous Language terms (`Conversation`, `Codex Thread`, `Neutral Brief`, `Backstage Cross-Check`, `Roundtable Ledger`, and `Resolution Brief`).
- **[Architecture Decision Records (`docs/adr/`)](docs/adr/)**:
  - [ADR 0001 — Use a Zero-Dependency CLI Companion Runner Over Synchronous MCP](docs/adr/0001-cli-companion-over-sync-mcp.md)
  - [ADR 0002 — Enforce Evidence-Gated Two-Round Cross-Checks and Fresh Post-Implementation Review](docs/adr/0002-evidence-gated-roundtable-and-fresh-review.md)

---

## Running Tests

Run the full automated test suite (manifest/domain invariants, delegation runner, roundtable controller, and isolated temporary-`$HOME` installer tests):

```bash
python3 -m pytest -v
```

---

## License

[MIT](LICENSE) © 2026 Shuieng
