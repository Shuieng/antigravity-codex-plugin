# 03: Isolated worktree mutations, process-group cancellation, cleanup, and review engines (`review` & `adversarial-review`)

**What to build:** Complete the `codex-delegate` vertical capability slice by adding isolated Git worktree write delegation (with strict non-Git rejection unless `--in-place` is explicit), temporary worktree cleanup, atomic process-group cancellation (`cancel` subcommand and `SIGINT`/`SIGTERM` forwarding), standard `review` and spec-grounded `adversarial-review` (`--spec`), and the concise `codex-delegate` `SKILL.md` with bilingual triggers and dynamic model/effort guidance.

**Blocked by:** 02: Read-only Codex Thread lifecycle (`status`, `start`, `reply`, `fork`) and adaptive run cache

**Status:** resolved

- [x] Passing `--write` on `start`, `reply`, or `fork` runs inside an isolated Git worktree by default (either managed Git worktree creation recorded in `meta.json` or `codex --worktree` with deterministic diffable worktree path) so the caller's main checkout remains clean; `--in-place` is required to mutate the current working directory directly.
- [x] Requesting `--write` without `--in-place` inside a non-Git directory fails fast with a clear error rather than silently mutating files in place; sandbox-bypass flags are never exposed.
- [x] `cleanup` cleanly removes temporary delegated worktrees (by `run_id` or `--all` merged/abandoned worktrees) without harming the primary checkout.
- [x] `cancel <run_id>` and `SIGINT`/`SIGTERM` received by a running wrapper terminate the entire underlying Codex process group cleanly and update `meta.json` status.
- [x] `review` runs read-only bug/regression review (`--uncommitted`, `--base`, `--commit`, or custom instructions), and `adversarial-review` runs a fresh read-only skeptical architecture/risk challenge supporting `--spec <path>` (such as a `Resolution Brief`), `--base` / `--uncommitted`, and strict `file:line` grounding rules.
- [x] `skills/codex-delegate/SKILL.md` follows progressive-disclosure best practices, includes English + Chinese trigger phrases, documents dynamic model/reasoning-effort selection, and requires outputs to match the user's conversation language.
