<div align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset=".github/assets/hero-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset=".github/assets/hero-light.svg">
    <img src=".github/assets/hero-light.svg" alt="antigravity-codex-plugin hero banner" width="100%">
  </picture>

  <br><br>

  <p>
    <a href="https://github.com/yss-off/antigravity-codex-plugin/actions/workflows/test.yml"><img src="https://img.shields.io/github/actions/workflow/status/yss-off/antigravity-codex-plugin/test.yml?branch=main&style=flat-square&label=tests" alt="Tests"></a>
    <a href="https://github.com/yss-off/antigravity-codex-plugin/releases"><img src="https://img.shields.io/github/v/release/yss-off/antigravity-codex-plugin?style=flat-square&color=0ea5e9&label=release" alt="Release"></a>
    <img src="https://img.shields.io/badge/python-3.9%2B%20stdlib--only-10b981?style=flat-square" alt="Python 3.9+ stdlib only">
    <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-64748b?style=flat-square" alt="MIT License"></a>
  </p>

  <p>
    <strong>English</strong> · <a href="README.zh-CN.md">简体中文</a>
    &nbsp;&nbsp;|&nbsp;&nbsp;
    <a href="#quick-start">Quick Start</a> ·
    <a href="#why-antigravity-codex-plugin">Why</a> ·
    <a href="#how-it-works">Workflow</a> ·
    <a href="#architecture">Architecture</a> ·
    <a href="#cli-reference">CLI Reference</a>
  </p>
</div>

---

## Quick Start

Install directly from GitHub in one command:

```bash
agy plugin install https://github.com/yss-off/antigravity-codex-plugin
```

Verify the plugin inside Antigravity at `customization://antigravity-codex-plugin` and run a one-shot Codex CLI preflight:

```bash
python3 ~/.gemini/config/plugins/antigravity-codex-plugin/skills/codex-delegate/scripts/codex_run.py status
```

Then invoke its bundled skills (`codex-delegate` & `codex-roundtable`) naturally inside any Antigravity `Conversation`:

| What you want | Example prompt in Antigravity |
| :--- | :--- |
| **Deep background audit** | *"Delegate a read-only `xhigh` architecture audit of this module to Codex."* |
| **Safe isolated code edits** | *"Ask Codex to refactor the retry loop in an isolated Git worktree so I can review the diff first."* |
| **Three-way roundtable** | *"Start a three-way roundtable with Codex to compare our caching designs."* |
| **Unbiased post-edit review** | *"Run a fresh adversarial review on my uncommitted changes against the spec."* |

<details>
<summary><b>Alternative: Clean runtime copy, developer <code>--link</code> mode, &amp; rollback (<code>install_local.sh</code>)</b></summary>

<br>

Use `scripts/install_local.sh` if you prefer copying only clean runtime assets (`plugin.json`, `README.md`, `assets`, `rules`, `skills`, with `__pycache__` stripped) into `~/.gemini/config/plugins/antigravity-codex-plugin`, automatic backup/restore of pre-existing standalone `codex-roundtable` / `codex-delegate` skills, or symlink-based live development:

```bash
git clone https://github.com/yss-off/antigravity-codex-plugin.git
cd antigravity-codex-plugin

# Default: standalone runtime copy (compatible with both Antigravity App/IDE and `agy` CLI)
./scripts/install_local.sh install

# Optional developer mode: live symlinks into this checkout
./scripts/install_local.sh install --link

# Inspect install mode (copy vs link), runtime assets, and backup state
./scripts/install_local.sh status
./scripts/install_local.sh status --json

# Clean uninstall & automatic restore of backed-up standalone skills
./scripts/install_local.sh uninstall
```

*(If installed directly via `agy plugin install`, uninstall with `agy plugin uninstall antigravity-codex-plugin`. Custom paths are supported via `GEMINI_CONFIG_DIR` and `CODEX_DELEGATE_CACHE_DIR`.)*

</details>

---

## Why `antigravity-codex-plugin`?

Running Codex synchronously through external MCP tools hits a hard **3-minute timeout wall** and leaves multi-agent design discussions vulnerable to prompt anchoring, sycophancy, and self-review bias.

| Bottleneck | Without this plugin | With `antigravity-codex-plugin` |
| :--- | :--- | :--- |
| **Long audits & debugging** | Hard-killed at 3:00; raw streams flood your `Conversation` | Unbounded async process groups (`start_new_session`); compact ≤ 8 KB reactive envelope |
| **Delegated code edits** | Mutates your active working tree directly | `--write` defaults to an isolated temporary Git worktree; audit diff before applying |
| **Multi-agent debates** | Prompt anchoring, polite flips, and jargon soup | Blind `Neutral Brief` + tiered 2–3 sub-track investigation + 1-pass gap fill & `Backstage Cross-Check` (cap: 2) + plain-language synthesis |
| **Context compaction** | `/compact` wipes prior facts & agreements | Disk-backed Three-Bucket `Roundtable Ledger` + clean `Codex Thread` rotation at ≥ 1M tokens |
| **Post-edit review** | Co-design thread validates its own assumptions | Mandatory `adversarial-review --fresh` in a brand-new `Codex Thread` against the `Resolution Brief` |

---

## How It Works

<div align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset=".github/assets/workflow-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset=".github/assets/workflow-light.svg">
    <img src=".github/assets/workflow-light.svg" alt="codex-delegate and codex-roundtable workflow showcase" width="100%">
  </picture>
</div>

---

## Architecture

<div align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset=".github/assets/architecture-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset=".github/assets/architecture-light.svg">
    <img src=".github/assets/architecture-light.svg" alt="antigravity-codex-plugin system architecture diagram" width="100%">
  </picture>
</div>

| Component | Path | Responsibility |
| :--- | :--- | :--- |
| **Plugin Manifest** | `plugin.json` | Registers `antigravity-codex-plugin` (`customization://antigravity-codex-plugin`), metadata, and starter prompts. |
| **Routing Rule** | `rules/AGENTS.md` | Ultra-thin (≤ 3 non-empty lines, zero frontmatter) rule steering Codex tasks off 3-minute sync MCP. |
| **Delegation Skill & Runner** | `skills/codex-delegate/` | Async `Codex Thread` lifecycle, isolated worktree writes, and diff reviews via `scripts/codex_run.py`. |
| **Roundtable Skill & Controller** | `skills/codex-roundtable/` | Three-Bucket `Roundtable Ledger`, session spawning, and `Resolution Brief`s via `scripts/roundtable_ctl.py`. |

---

## CLI Reference

<details>
<summary><b>1. Delegation Runner (<code>skills/codex-delegate/scripts/codex_run.py</code>) — 8 subcommands &amp; examples</b></summary>

<br>

| Subcommand | Default Sandbox | Purpose |
| :--- | :--- | :--- |
| `status` | Read-only probe | Inspect launcher resolution, live proxy TCP reachability (`proxy_url`, `proxy_reachable`), `codex --version`, config defaults, and cache root. |
| `start` | `read-only` | Start a new `Codex Thread` via `--prompt-file` or `stdin` (`-`); supports `--fresh` (disables Codex persistent memories by default unless `--with-memories` is set), `--write` (isolated worktree), and `--in-place`. |
| `reply` | `read-only` | Resume an existing `Codex Thread` (`<thread_id>` or `--last`), automatically inspecting active thread worktrees with enforced sandboxing. |
| `fork` | `read-only` | Branch an existing `Codex Thread` (`<thread_id>`) into an independent `Codex Thread` (`--write` creates a fresh worktree by default). |
| `review` | `read-only` | Grounded bug and regression review (`--uncommitted`, `--base <branch>`, `--commit <sha>`, or custom focus via `stdin`/`--prompt-file`). |
| `adversarial-review` | `read-only` (`--fresh`) | Skeptical architecture, rollback, and edge-case audit with `file:line` citations, memory isolation, optional `--spec <path>`, and `--files <path>` (untracked-file aware). |
| `cancel` | Process-group signal | Terminate an active background `<run_id>` across its entire child process group (`SIGTERM` → `SIGKILL`) and mark `meta.json` cancelled without overwriting finished runs. |
| `cleanup` | Worktree maintenance | Remove delegated temporary Git worktrees cleanly by `<run_id>` or `--all` without touching your primary checkout. |

```bash
RUNNER="$HOME/.gemini/config/plugins/antigravity-codex-plugin/skills/codex-delegate/scripts/codex_run.py"

# Preflight readiness check
python3 "$RUNNER" status

# Deep read-only architectural audit (unbounded background duration)
python3 "$RUNNER" start --cwd . --reasoning-effort xhigh --prompt-file brief.md

# Continue or fork a Codex Thread via stdin (zero shell-escaping hazards)
python3 "$RUNNER" reply <thread_id> - <<'EOF'
Verify edge cases in error recovery.
EOF
python3 "$RUNNER" fork <thread_id> - <<'EOF'
Explore a lock-free alternative.
EOF

# Authorized write delegation inside an isolated Git worktree
python3 "$RUNNER" start --cwd . --write --prompt-file task.md

# Standard review & fresh post-implementation adversarial review
python3 "$RUNNER" review --cwd . --uncommitted
python3 "$RUNNER" adversarial-review --fresh --cwd . --spec resolution_brief.md --base main

# Cancel active runs or clean up temporary worktrees
python3 "$RUNNER" cancel <run_id>
python3 "$RUNNER" cleanup --all
```

</details>

<details>
<summary><b>2. Roundtable Controller (<code>skills/codex-roundtable/scripts/roundtable_ctl.py</code>) — 7 subcommands &amp; examples</b></summary>

<br>

| Subcommand | Purpose |
| :--- | :--- |
| `init` | Initialize a new Three-Bucket `Roundtable Ledger` (`ledger.json` + `ledger.md`) for in-place deliberation. |
| `show` | Recover compact `Roundtable Ledger` state in one call (supports conversation-ID aliases across `/btw` promotions and `/compact`). |
| `update` | Record `Codex Thread` IDs, real context occupancy (`--context-tokens`/`--context-window`) or net input tokens (`--add-net-input-tokens`), and Three-Bucket updates. |
| `rotate-check` | Evaluate whether a major topic shift, ≥ 70% context utilization, or ≥ 1,000,000 net input tokens warrants rotating to a `--fresh` `Codex Thread`. |
| `spawn` | Emit `handoff_brief.md` and create a dedicated roundtable `Conversation` via `ConversationService` (falling back to a copy-paste prompt if offline). |
| `reopen` | Reopen a resolved `Roundtable Ledger` back to `active` when decisions or scope are amended before implementation. |
| `resolve` | Archive open trade-offs, lock final decisions into `resolution_brief.md` (`--standalone` suppresses return links while preserving lineage; `--replace-decisions` amends), and print the `--fresh` review command (with optional `--base` / `--files`). |

```bash
RT_CTL="$HOME/.gemini/config/plugins/antigravity-codex-plugin/skills/codex-roundtable/scripts/roundtable_ctl.py"

# Initialize in-place or spawn a dedicated roundtable Conversation
python3 "$RT_CTL" init --topic "Worktree isolation contract"
python3 "$RT_CTL" spawn --topic "Worktree isolation contract" --question "Compare managed git worktrees vs in-place mutations"

# Update Three-Bucket ledger state and check thread rotation
python3 "$RT_CTL" update --roundtable-id <id> --codex-thread-id <tid> --increment-round --add-input-tokens 42000 --add-fact "codex_run.py uses start_new_session=True"
python3 "$RT_CTL" rotate-check --roundtable-id <id>

# Conclude deliberation into a settled Resolution Brief
python3 "$RT_CTL" resolve --roundtable-id <id> --decision "Default --write to isolated Git worktrees" --verify "python3 -m pytest -v"
```

</details>

<details>
<summary><b>3. Prerequisites &amp; Safety Guardrails</b></summary>

<br>

**Prerequisites**
- **OpenAI Codex CLI** (`@openai/codex`) installed and authenticated (`codex --version`). Resolved strictly in order: `$CODEX_BIN` → `~/.local/bin/codex` (preserving local proxy wrappers such as `clash-proxy.env`) → newest NVM `@openai/codex` binary → system `PATH`.
- **Python 3.9+** (standard library only — zero third-party `pip` runtime dependencies).
- **Git** (for diff review and isolated `--write` worktrees).

**Safety Guardrails**
- **Read-Only Default**: `start`, `reply`, `fork`, `review`, and `adversarial-review` explicitly force `read-only` sandboxing on every run regardless of `~/.codex/config.toml` defaults; overriding sandbox/approval flags via `-c/--config` is rejected, `--add-dir` requires `--write`, and `--dangerously-bypass-approvals-and-sandbox` is never exposed.
- **Isolated `--write` Worktrees**: Write runs execute inside a temporary Git worktree recorded in `meta.json`; non-Git directories fail fast unless `--in-place` is passed explicitly.
- **Stdin / File Prompt Transport**: Prompts travel exclusively over `stdin` or `--prompt-file`, eliminating shell-escaping corruption on code blocks, quotes, backticks, and formulas.
- **Process-Group Cleanup**: Runs execute in dedicated process groups (`start_new_session=True`), so `cancel` or `SIGINT`/`SIGTERM` reaps the entire subprocess tree cleanly.
- **Observability & Codex Desktop Visibility**: Live `thread_id`, `progress` counters, and non-fatal `warnings` stream into `meta.json` alongside `events.jsonl`. Because Codex Desktop filters out headless `codex exec` runs (`source='exec'`), inspect or attach in a server terminal with `codex resume --include-non-interactive` or `codex resume <thread_id>`.

</details>

---

## Documentation, Tests & License

- **Domain Glossary**: [GLOSSARY.md](GLOSSARY.md) — canonical definitions for `Conversation`, `Codex Thread`, `Neutral Brief`, `Backstage Cross-Check`, `Roundtable Ledger`, and `Resolution Brief`.
- **Architecture Decision Records**: [docs/adr/](docs/adr/) — [ADR 0001](docs/adr/0001-cli-companion-over-sync-mcp.md) (CLI companion over sync MCP) & [ADR 0002](docs/adr/0002-evidence-gated-roundtable-and-fresh-review.md) (evidence-gated cross-check & `--fresh` review).
- **Automated Test Suite**: run `python3 -m pytest -v` (50 tests covering manifest invariants, async runner, roundtable controller, tiered investigation & plain-language/anti-recursion prompt contracts, and isolated `$HOME` installer/rollback flows).
- **License**: [MIT](LICENSE) © 2026 Shuieng
