# Pair Complementary Models Through Foreground Human-Language Mediation

Working directly with Codex imposes high cognitive load because its output is dense, telegraphic shorthand written as if addressing another machine, while relying on a single AI assistant produces a one-sided monologue prone to blind spots and polite agreement. We pair two complementary personalities—the communicative, big-picture host assistant in the Antigravity `Conversation` and the relentless, detail-obsessed `Codex Thread`—placing full responsibility for context-rich downward task framing, noise filtering, and plain-language causal synthesis on the foreground host while letting Codex stay sharp and unthrottled backstage across delegation, blind `Neutral Brief` deliberation, and `--fresh` adversarial review.

## Considered Options

- **Thin pass-through wrapper around Codex**: Rejected because forwarding vague user prompts downward or relaying raw Codex shorthand upward preserves single-model blind spots and forces the human to decode machine-dense output.
- **Forcing Codex prompts to imitate conversational tutorials**: Rejected because spending Codex's generation budget on chatty prose dulls its high-density code and edge-case reasoning; backstage prompts require only language/terminology alignment and exact `file:line` evidence.

## Consequences

- Product positioning, skill workflows, and user-facing outputs lead with complementary dual-model collaboration and plain-language human mediation, treating timeout-free process groups, isolated Git worktrees, and the durable `Roundtable Ledger` as supporting reliability infrastructure rather than primary value claims.
- Every `codex-delegate` and `codex-roundtable` workflow must enrich underspecified human requests with repository context before launching a `Codex Thread`, verify returned claims against source code, and translate findings into everyday cause-and-effect prose backed by raw `last_message.md` pointers.
