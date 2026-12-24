# Claude usage report (not yet implemented)

Planned script that summarises Claude Code token usage and cost per session, agent and skill for this project.

Until it exists, `/cost-report` falls back to the built-in `/cost` command.

## Planned behaviour

- Input: Claude Code session transcripts for this project (`~/.claude/projects/<project>/*.jsonl`).
- Output: a table per session with input, output, cache-read and cache-write tokens, the model, and an estimated cost.
- Prices: read from a config file, not hard-coded. Confirm current prices on the Anthropic pricing page before use.
