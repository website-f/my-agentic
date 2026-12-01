# Claude Code on the laptop, from My Agentic (and back)

Two connections, both started by the owner in **Settings > Claude Code on my laptop**:

1. **My Agentic -> Claude Code** (the bridge). From the web chat or your own WhatsApp chat with
   the bot: "what is Claude Code doing?", "ask Claude Code in my-agentic to fix the failing test",
   "tell Claude to also commit it". The answer comes back into the same chat; a long one on
   WhatsApp comes as its beginning plus the full text as a `.md` file (kept in Files >
   "Claude Code").
2. **Claude Code -> My Agentic** (MCP). A Claude Code session can message you on WhatsApp
   ("done, here is the summary"), send a notice, read your WhatsApp and My Agentic chats and your
   tasks, or ask your My Agentic agent something.

## 1. The bridge

```
WhatsApp / web chat ──> My Agentic agent ──(claude_code_ask)──> job queue (valkey)
                                                                   ^      │
laptop: bridge.py ──── GET /api/claude-bridge/next (long poll) ────┘      │
        runs `claude -p` in an allowed folder (prompt on stdin)           │
        POST /api/claude-bridge/jobs/{id}/events, /result ────────────────┘
                                   └─> the answer is posted into the chat that asked
```

Install it on the laptop: [tools/claude-bridge/README.md](../tools/claude-bridge/README.md)
(a laptop token from Settings, `bridge.py --init`, fill in the folders, `--check`, then a
scheduled task running `pythonw bridge.py`).

What the agent can do (owner only):

| tool | what it does |
| --- | --- |
| `claude_code_status` | laptop online?, its folders, running/waiting and recent jobs |
| `claude_code_ask(folder, prompt, continue_session?)` | queue a job; returns at once; the answer is posted into the chat |
| `claude_code_result(job_id?)` | one job's status and answer |

`continue_session` resumes the last Claude Code conversation that **this chat** had in that
folder (`claude -p --resume <session>`). One job per folder at a time; others wait on the
laptop. A job waits up to a day for an offline laptop, then the chat is told it did not run. A
job the laptop loses (it restarted mid-job) is reported as failed after ~3 minutes.

### Safety

- Only the owner: the tools are in the owner's private set (never offered to people given
  WhatsApp access, at any level), and each call checks again: the owner, in the web chat or the
  owner's own WhatsApp chat with the bot, never a group.
- Only when the owner's own latest message mentions Claude, so text the AI reads (an email, a
  web page, a WhatsApp message) cannot start work on the laptop by itself.
- On the laptop: only folders listed in its config (a name, or the exact path; subfolders only
  when `allow_subfolders`); the prompt goes to `claude` on stdin (never a shell or the command
  line); no permission bypass: your own Claude Code permission settings apply, plus the
  optional `allowed_tools` / `permission_mode` you put in the laptop's config. In `-p` mode
  anything that would ask for permission is refused.
- Tokens are random (32 bytes), stored hashed (sha256) in valkey, shown once, revocable in
  Settings, and stop working if their maker is no longer the owner. The laptop's token can only
  take and report jobs; the MCP token can only use the MCP tools below.

### Endpoints

| method | path | who |
| --- | --- | --- |
| GET | `/api/claude-bridge` | owner (web): laptop, tokens, recent jobs |
| POST | `/api/claude-bridge/tokens` `{scope: bridge\|mcp}` | owner: the token, once |
| DELETE | `/api/claude-bridge/tokens/{id}` | owner: revoke |
| POST | `/api/claude-bridge/jobs/{id}/cancel` | owner: a waiting job |
| GET | `/api/claude-bridge/next?wait=25` | laptop token |
| POST | `/api/claude-bridge/heartbeat` | laptop token |
| POST | `/api/claude-bridge/jobs/{id}/events` | laptop token |
| POST | `/api/claude-bridge/jobs/{id}/result` | laptop token |
| POST | `/api/mcp` | MCP token |

## 2. My Agentic as an MCP server for Claude Code

In Settings, **New MCP token for Claude Code**, then on the laptop (the page shows this line
with your token filled in):

```powershell
claude mcp add --transport http --scope user my-agentic https://my.oriondesk.space/api/mcp --header "Authorization: Bearer mam_..."
```

`--scope user` makes it available in every project on the laptop (leave it out for the current
project only). Check with `claude mcp list` (it should show `my-agentic ... connected`), or
`/mcp` inside a session. Remove with `claude mcp remove my-agentic`.

The server speaks MCP streamable HTTP (protocol 2025-06-18) with plain JSON answers; it is
under `/api/` so the web container's existing `/api/` proxy reaches it (no nginx change).

Tools:

| tool | what it does |
| --- | --- |
| `whatsapp_send_to_me(text, file_name?, file_text?, file_base64?)` | a message (and a file) to your own WhatsApp chat with the bot |
| `notify(text, title?)` | a notice: the app's bell and your phone / Telegram / WhatsApp as set up |
| `whatsapp_chats(limit?)` | your WhatsApp chats, newest first |
| `whatsapp_messages(chat, limit?)` | one chat's newest messages |
| `my_agentic_ask(prompt)` | one turn with your main agent, in the conversation "Claude Code" (up to 100 s; it cannot call Claude Code back) |
| `my_agentic_chats(session_id?, limit?)` | your conversations with your AI, or one's messages |
| `tasks_status(limit?)` | your tasks: counts, open ones and the last 7 days |

Tip for long jobs, in a project's `CLAUDE.md`: "When a task takes more than a few minutes, end
by calling my-agentic whatsapp_send_to_me with a short summary."
