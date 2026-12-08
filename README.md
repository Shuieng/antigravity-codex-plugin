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
    <a href="#see-the-difference">Before vs. After</a> ·
    <a href="#quick-start">Quick Start</a> ·
    <a href="#why-antigravity-codex-plugin">Why</a> ·
    <a href="#how-it-works">Workflow</a> ·
    <a href="#architecture">Architecture</a> ·
    <a href="#cli-reference">CLI Reference</a>
  </p>
</div>

---

## See the Difference

Codex is relentless at digging into codebases and spotting subtle edge cases—**but talking to it directly feels like decoding telegraphic shorthand written for another AGI**, while working with a single AI traps you in a polite one-model monologue. `antigravity-codex-plugin` lets Antigravity drive Codex behind the scenes, verify every claim against source code, drop false alarms, and speak back in plain human language.

<table>
<tr>
<th width="50%">Without Plugin — Raw Codex Output</th>
<th width="50%">With <code>antigravity-codex-plugin</code> — Mediated Pairing</th>
</tr>
<tr>
<td valign="top">

```text
is_meta_run_active: pid!=None short-circuits
runner_pid check post-child exit -> false
stale_running window; parse_events_jsonl
events_fallback w/o turn.completed bypasses
partial_output gate; also consider refactoring
arg parser in L420 for cleaner dispatch.
```

- Dense shorthand you have to decode line by line
- Real P1 bugs mixed with unverified style nitpicks
- You manually paste repo context & guardrails every turn

</td>
<td valign="top">

**Bottom line:** Found **2 real reliability bugs** (verified in source; dropped 1 stylistic nitpick):

1. **Brief false "stale" window:** Right after the child process exits, the status check skipped verifying the live wrapper PID, so a run that was still saving its final report could briefly look crashed.
2. **Truncated fallback logs marked complete:** If `events.jsonl` fallback lacked a `turn.completed` event, a cut-off output slipped past the `partial=true` warning.

*Full Codex transcript preserved in `last_message.md`.*

</td>
</tr>
</table>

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

Then just talk naturally in any Antigravity `Conversation`—pick the collaboration mode that fits your moment:

| Collaboration Mode | When to reach for it | Example prompt in Antigravity |
| :--- | :--- | :--- |
| **Lightweight 2nd Opinion**<br>`codex-delegate` | Stubborn bugs, risky assumptions, or quick sanity checks | *"This retry bug keeps coming back—bring in a fresh pair of eyes, trace the root cause, and explain it clearly."* |
| **Safe Worktree Coding**<br>`codex-delegate --write` | Delegated refactors without touching your active branch | *"Refactor the scheduler loop in an isolated Git worktree, verify the diff, and walk me through the changes."* |
| **Blind 3-Way Roundtable**<br>`codex-roundtable` | High-stakes architecture, design, or trade-off decisions | *"We need to decide between these two caching architectures—let's run a blind roundtable with Codex to surface real trade-offs."* |
| **Fresh Unbiased Audit**<br>`adversarial-review --fresh` | Post-edit diff verification against a settled plan | *"Audit my uncommitted changes against the settled plan in a fresh thread, filter out nitpicks, and flag must-fix risks."* |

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

### Updating & Release Notifications

Plugins installed from a GitHub URL or local clone do **not** auto-update in the background. To upgrade to the latest release (your enabled/disabled setting in Antigravity is preserved):

- **Installed via `agy plugin install`**: re-run `agy plugin install https://github.com/yss-off/antigravity-codex-plugin` to overwrite the existing installation in place.
- **Installed via `install_local.sh`**: run `git pull && ./scripts/install_local.sh install` in your clone (or just `git pull` when using `--link`).
- **Check version & get notified**: run `agy plugin list` to inspect your installed version, and click **Watch → Custom → Releases** on GitHub to receive notifications whenever a new release is published.

---

## Why `antigravity-codex-plugin`?

`antigravity-codex-plugin` pairs two **complementary models**—Antigravity's communicative, big-picture host assistant × Codex's relentless, detail-obsessed engine—for genuine **1 + 1 > 2** collaboration, backed by a zero-dependency execution foundation.

| Core Pain Point | Solo AI / Raw Codex / Sync MCP | With `antigravity-codex-plugin` |
| :--- | :--- | :--- |
| **Codex doesn't speak human** | Raw Codex dumps dense shorthand; humans waste effort writing strict prompts and decoding replies | **Foreground human-language mediation**: Antigravity enriches your plain request with repo context downward, verifies claims & filters false positives upward, and delivers clear cause-and-effect prose (linking raw `last_message.md`) |
| **Single-AI monologue** | One model misses corners, agrees politely, or reviews its own assumptions | **Complementary dual-model synergy**: lightweight second-opinion checks (`codex-delegate`), blind 2–3 sub-track roundtables + 1-pass gap fill (`codex-roundtable`), and memory-isolated `--fresh` adversarial review |
| **Long audits & black-box stalls** | Sync MCP kills runs at 3:00 and floods context; long runs feel like a silent black box | **Async process-group foundation**: unbounded background runs, live `runs` progress inspection, explicit `partial=true` crash guards, and compact ≤ 8 KB envelopes |
| **Risky edits & `/compact` amnesia** | Direct edits dirty your branch; `/compact` wipes decisions or stacks conflicting revisions | **Isolated Git worktrees + durable bilingual ledger**: `--write` isolates changes in temp worktrees; `Roundtable Ledger` upserts keyed decisions (`D1:`), keeps guardrails across thread rotations, and renders matched EN/ZH briefs |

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
| **Routing Rule** | `rules/AGENTS.md` | Ultra-thin (≤ 3 non-empty lines, zero frontmatter) router for explicit delegation, proactive second-opinion checks, and roundtables off sync MCP. |
| **Delegation Skill & Runner** | `skills/codex-delegate/` | Foreground enrichment/verification, async `Codex Thread` lifecycle, live `runs` progress, isolated worktree writes, and diff reviews via `scripts/codex_run.py`. |
| **Roundtable Skill & Controller** | `skills/codex-roundtable/` | Tiered blind investigation, bilingual Three-Bucket `Roundtable Ledger`, session spawning, and `Resolution Brief`s via `scripts/roundtable_ctl.py`. |

---

## CLI Reference

<details>
<summary><b>1. Delegation Runner (<code>skills/codex-delegate/scripts/codex_run.py</code>) — 9 subcommands &amp; examples</b></summary>

<br>

| Subcommand | Default Sandbox | Purpose |
| :--- | :--- | :--- |
| `status` | Read-only probe | Inspect launcher resolution, live proxy TCP reachability (`proxy_url`, `proxy_reachable`), `codex --version`, config defaults, and cache root. |
| `runs` | Read-only probe | Inspect active or recent Codex runs (`runs [run_id]`, `--active`, `--last`, `--limit N`, `--json`) for elapsed time, completed commands, and `partial_output` markers. |
| `start` | `read-only` | Start a new `Codex Thread` via `--prompt-file` or `stdin` (`-`); supports `--fresh` (disables Codex persistent memories by default unless `--with-memories` is set), `--write` (isolated worktree), and `--in-place`. |
| `reply` | `read-only` | Resume an existing `Codex Thread` (`<thread_id>` or `--last`), automatically inspecting active thread worktrees with enforced sandboxing. |
| `fork` | `read-only` | Branch an existing `Codex Thread` (`<thread_id>`) into an independent `Codex Thread` (`--write` creates a fresh worktree by default). |
| `review` | `read-only` | Grounded bug and regression review (`--uncommitted`, `--base <branch>`, `--commit <sha>`, or custom focus via `stdin`/`--prompt-file`). |
| `adversarial-review` | `read-only` (`--fresh`) | Skeptical architecture, rollback, and edge-case audit with `file:line` citations, memory isolation, language alignment (`--lang auto\|en\|zh`), optional `--spec <path>`, and `--files <path>` (untracked-file aware). |
| `cancel` | Process-group signal | Terminate an active background `<run_id>` across its entire child process group (`SIGTERM` → `SIGKILL`) and mark `meta.json` cancelled without overwriting finished runs. |
| `cleanup` | Worktree maintenance | Remove delegated temporary Git worktrees cleanly by `<run_id>` or `--all` without touching your primary checkout. |

All five execution commands accept `--reasoning-effort` (`none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`, `ultra`) and `--service-tier <tier>`. The runner forwards these as requested values and records them in `meta.json`. Tier names use 1–32 ASCII letters, digits, underscores, or hyphens. Use either `--service-tier` or a top-level `-c service_tier=...` override. Use full long options or documented short options such as `-m` and `-i`.

`--timeout <seconds>` caps total runtime. `--idle-timeout <seconds>` stops a run after a period without stdout or stderr bytes or growth in its own rollout file. Both accept finite positive seconds and are disabled by default. Timeout exits with code `124`, and `runs --json` displays the `wall` or `idle` reason. Cancellation takes precedence.

`CODEX_DELEGATE_MAX_SANDBOX` accepts `read-only` or `workspace-write`. The read-only ceiling rejects `--write`, `--in-place`, and `--add-dir` and allows read-only replies to reuse an existing worktree. Set no ceiling by unsetting the variable. `status` reports invalid values, and `runs`, `cancel`, and `cleanup` remain usable. `CODEX_DELEGATE_MAX_INLINE_BYTES` sets the default inline response byte limit (`--max-inline-bytes` takes precedence; default `8192`, must be a positive integer).

`status` reads `$CODEX_HOME/models_cache.json` offline and shows visible models and their capabilities under `model_catalog`. `CODEX_HOME` defaults to `~/.codex`. If the cache is unavailable, the catalog reports the configured model when present and explains the fallback. The runner removes inherited `CODEX_THREAD_ID` and `CODEX_SESSION_ID` and sets `NO_COLOR=1` in the child environment.

`last_message.md`, `stderr.log`, and runner diagnostics mask proxy credentials. Keep `events.jsonl` and `prompt.txt` private. They contain the raw event stream and submitted prompt.

```bash
RUNNER="$HOME/.gemini/config/plugins/antigravity-codex-plugin/skills/codex-delegate/scripts/codex_run.py"

# Preflight readiness check & active run inspection
python3 "$RUNNER" status
python3 "$RUNNER" runs --active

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
| `init` | Initialize a new Three-Bucket `Roundtable Ledger` (`ledger.json` + `ledger.md`) for in-place deliberation (`--lang auto\|en\|zh`). |
| `show` | Recover compact `Roundtable Ledger` state in one call (supports conversation-ID aliases across `/btw` promotions and `/compact`). |
| `update` | Record `Codex Thread` IDs, real context occupancy (`--context-tokens`/`--context-window`) or net input tokens (`--add-net-input-tokens`), and Three-Bucket updates (keyed `D1:`/`H1:` upsert). |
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
python3 "$RT_CTL" resolve --roundtable-id <id> --decision "D1: Default --write to isolated Git worktrees" --verify "python3 -m pytest -v"
```

</details>

<details>
<summary><b>3. Prerequisites &amp; Safety Guardrails</b></summary>

<br>

**Prerequisites**
- Install and authenticate the **OpenAI Codex CLI** (`@openai/codex`). The runner checks `$CODEX_BIN`, `~/.local/bin/codex` (including local proxy wrappers), the newest NVM `@openai/codex` binary, then system `PATH`. On macOS it then checks `Codex.app` in the system and user Applications directories.
- **Python 3.9+** (standard library only — zero third-party `pip` runtime dependencies, verified across Python 3.9–3.13 in CI).
- **Git** (for diff review and isolated `--write` worktrees).

**Safety Guardrails**
- **Read-Only Default**: `start`, `reply`, `fork`, `review`, and `adversarial-review` explicitly force `read-only` sandboxing on every run regardless of `~/.codex/config.toml` defaults; overriding sandbox/approval flags via `-c/--config` is rejected, `--add-dir` requires `--write`, and `--dangerously-bypass-approvals-and-sandbox` is never exposed.
- **Isolated `--write` Worktrees**: Write runs execute inside a temporary Git worktree recorded in `meta.json`; non-Git directories fail fast unless `--in-place` is passed explicitly.
- **Stdin / File Prompt Transport**: Prompts travel exclusively over `stdin` or `--prompt-file`, eliminating shell-escaping corruption on code blocks, quotes, backticks, and formulas.
- **Process-Group Cleanup**: Runs execute in dedicated process groups (`start_new_session=True`), so `cancel` or `SIGINT`/`SIGTERM` reaps the entire subprocess tree cleanly.
- **Observability & Codex Desktop Visibility**: Live `thread_id`, `progress` counters, and non-fatal `warnings` stream into `meta.json` alongside `events.jsonl`. Because Codex Desktop filters out headless `codex exec` runs (`source='exec'`), inspect or attach in a server terminal with `codex resume --include-non-interactive` or `codex resume <thread_id>`.

</details>

---

## Documentation, Community & License

- **Domain Glossary**: [GLOSSARY.md](GLOSSARY.md) — canonical definitions for `Conversation`, `Codex Thread`, `Neutral Brief`, `Backstage Cross-Check`, `Roundtable Ledger`, and `Resolution Brief`.
- **Architecture Decision Records**: [docs/adr/](docs/adr/) — [ADR 0001](docs/adr/0001-cli-companion-over-sync-mcp.md) (CLI companion over sync MCP), [ADR 0002](docs/adr/0002-evidence-gated-roundtable-and-fresh-review.md) (evidence-gated cross-check & `--fresh` review), & [ADR 0003](docs/adr/0003-pair-complementary-models-with-foreground-human-mediation.md) (complementary dual-model pairing & foreground plain-language mediation).
- **Release History & Community**: [CHANGELOG.md](CHANGELOG.md) · [CONTRIBUTING.md](CONTRIBUTING.md) · [SECURITY.md](SECURITY.md)
- **Automated Test Suite**: run `python3 -m pytest -v` (verified across Python 3.9, 3.11, 3.12, and 3.13 in GitHub Actions).
- **License**: [MIT](LICENSE) © 2026 Shuieng
