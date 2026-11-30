# Use a Zero-Dependency CLI Companion Runner Over Synchronous MCP

Antigravity enforces a hard three-minute synchronous timeout on external MCP tool calls, which terminates deep reasoning, repository-wide audits, and multi-turn `Codex Thread` exchanges while discarding intermediate progress. We execute Codex CLI asynchronously via a standard-library Python companion runner invoked through background command execution, writing raw event streams and full outputs to an external cache and returning a compact envelope to the host `Conversation`.

## Considered Options

- **Synchronous MCP server (`codex-mcp-server`)**: Rejected for long-running work because the host transport enforces a three-minute wall-clock cutoff and streams noisy tool output into `Conversation` context.
- **Resident background daemon or custom polling MCP wrapper**: Rejected because stateful daemons add lifecycle drift, orphan-process hazards, and installation friction compared to per-invocation process groups (`start_new_session`) managed directly by the host task runner.

## Consequences

- Long-running `Codex Thread` runs complete without artificial timeouts and wake the `Conversation` reactively when finished, while the existing MCP server can remain untouched during migration.
- Every non-write invocation must explicitly enforce read-only sandboxing at the CLI boundary rather than trusting local user defaults, and cancellation must signal the entire child process group.
