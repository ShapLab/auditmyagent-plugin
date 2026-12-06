# AuditMyAgent for Claude Code

Git blame for all agent work. AuditMyAgent records every change your agents make to code, docs, tickets and data: which agent and model made it, for whom, what it was asked, and why.

Website: https://auditmyagent.dev · Dashboard: https://app.auditmyagent.dev

## Install

```bash
claude plugin marketplace add ShapLab/auditmyagent-plugin
```

```bash
claude plugin install auditmyagent@shaplab
```

Or inside Claude Code: `/plugin marketplace add ShapLab/auditmyagent-plugin`, then `/plugin install auditmyagent@shaplab`.

The plugin needs `python3` (3.9 or later) on your `PATH`. It has no other dependencies, runs in the background, and never blocks or slows the agent.

## Connect to your team's dashboard

Without an account, every event stays in a local log at `~/.auditmyagent/events.jsonl` on your machine.

To send events to the AuditMyAgent dashboard, set your org's API key (`amk_...`) in the environment Claude Code runs in, for example in `~/.zshrc`:

```bash
export AUDITMYAGENT_API_KEY=amk_...
```

Then restart Claude Code. Don't have a key? Email adi@shap-lab.com for access.

## Ask about the trail

The plugin adds read-only MCP tools, so you can ask Claude things like "which agent changed the pricing page to $20, and why?" or "who touched the Acme deal this week?":

| Tool | Answers |
|---|---|
| `search_changes` | Which writes or commands added or removed some text |
| `find_targets` | Which files, pages, tickets or records match a name |
| `target_history` | Who changed something, with which model, and why |
| `blame` | Each line of a file or page, credited to the change that last touched it |
| `session_trail` | Everything one agent session did, in order |
| `get_event` | One full record: input, diff, prompt, reasoning |

## Updates

Turn on automatic updates once: run `/plugin`, open **Marketplaces**, select **shaplab** and enable auto-update. Or update by hand:

```bash
claude plugin update auditmyagent@shaplab
```

Then restart Claude Code.

## What it records

For each prompt and tool call: the harness and model, the person running it, the target (file, doc, ticket or record), whether it was a read, write or command, the diff for file edits, the prompt, and the agent's reasoning. Secrets in common formats (API keys, tokens, private keys, passwords, credentials in URLs) are masked on your machine before anything is written or sent, and long values are truncated.

## Support and security

Questions and bugs: open an issue here or email adi@shap-lab.com. For security problems, see [SECURITY.md](SECURITY.md).

## License

Proprietary. See [LICENSE](LICENSE). Copyright © 2026 ShapLab.
