"""My Agentic: drive Claude Code on the owner's laptop from the chat, and let Claude Code
reach My Agentic back.

- store.py: owner-made tokens (hashed, revocable; scope "bridge" for the laptop, "mcp" for
  Claude Code's MCP connection), the job queue, the laptop's heartbeat. All in valkey (no
  table): jobs live 14 days, tokens until revoked.
- deliver.py: a finished job's answer posted into the chat that asked for it (WhatsApp via
  wa_bot.send_to_session, else an assistant message in the web conversation).
- mcp_server.py: My Agentic as a remote MCP server (streamable HTTP, JSON answers) at
  /api/mcp, for `claude mcp add --transport http ...`.

The laptop runs tools/claude-bridge/bridge.py: it only calls out (long-polls
/api/claude-bridge/next), runs `claude -p` in an allow-listed folder and posts the result.
See docs/REMOTE_CLAUDE.md.
"""
