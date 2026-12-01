# Claude Code bridge (the laptop side)

`bridge.py` lets My Agentic run Claude Code on this laptop when you ask from the web chat or
WhatsApp ("ask Claude Code in my-agentic to fix the failing test"). It only calls out to My
Agentic (no open port, works behind any router), runs `claude -p` in a folder you allowed and
sends the answer back into the chat. Python 3.10+ standard library only.

Full guide, including the MCP connection the other way: [docs/REMOTE_CLAUDE.md](../../docs/REMOTE_CLAUDE.md).

## Install (Windows)

1. In My Agentic: **Settings > Claude Code on my laptop > New laptop token**. Copy it (shown once).
2. Put `bridge.py` in `%USERPROFILE%\.my-agentic\` (stable, outside any repo) and make the config:

   ```powershell
   New-Item -ItemType Directory -Force $env:USERPROFILE\.my-agentic | Out-Null
   Copy-Item tools\claude-bridge\bridge.py $env:USERPROFILE\.my-agentic\bridge.py
   py $env:USERPROFILE\.my-agentic\bridge.py --init
   notepad $env:USERPROFILE\.my-agentic\claude-bridge.json
   ```

   Fill in `token` and `folders` (`{"name": "C:\\path\\to\\project"}`; only these folders can be
   used). Leave `permission_mode` null to keep your own Claude Code permission settings.
3. Check it: `py $env:USERPROFILE\.my-agentic\bridge.py --check` (folders, the `claude` command, the token; Settings then shows
   the laptop online).
4. Start it in the background at sign-in, either:

   - **Task Scheduler** (survives sign-out of the console window, restarts on failure):

     ```powershell
     $py = (Get-Command pythonw).Source
     $act = New-ScheduledTaskAction -Execute $py -Argument "`"$env:USERPROFILE\.my-agentic\bridge.py`""
     $trg = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
     $set = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 99 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit 0
     Register-ScheduledTask -TaskName "My Agentic Claude bridge" -Action $act -Trigger $trg -Settings $set
     Start-ScheduledTask -TaskName "My Agentic Claude bridge"
     ```

   - or a **Startup shortcut**: Win+R, `shell:startup`, new shortcut to
     `pythonw.exe "C:\Users\<you>\.my-agentic\bridge.py"`.

The log is `%USERPROFILE%\.my-agentic\claude-bridge.log`. Stop it with
`Stop-ScheduledTask -TaskName "My Agentic Claude bridge"` (or end `pythonw.exe`).

Keep the laptop from sleeping while you are away (Settings > System > Power), or jobs wait until
it wakes (a job waits up to a day).

## Config

`%USERPROFILE%\.my-agentic\claude-bridge.json` (outside any repo; `--config` or
`MY_AGENTIC_BRIDGE_CONFIG` for another place; `MY_AGENTIC_BRIDGE_TOKEN` overrides the token):

| key | meaning |
| --- | --- |
| `server` | `https://my.oriondesk.space` |
| `token` | the laptop token (`mab_...`) |
| `folders` | `{name: path}`: the only places Claude Code runs; the chat names them |
| `allow_subfolders` | also accept a path inside one of them (default false) |
| `claude` | the command (default `claude` on PATH) |
| `timeout_minutes` | a job is stopped after this long (default 30) |
| `permission_mode` | null = your Claude Code settings; or `default`, `acceptEdits`, `plan` |
| `allowed_tools` | tools allowed without asking, e.g. `["Read", "Grep", "Glob", "Edit", "Bash(npm test:*)"]` |
| `model` | a Claude model alias for these jobs, or null |
| `max_parallel` | jobs at once across folders (one per folder always) |
| `progress` | stream progress to My Agentic (default true) |

In `claude -p` (no one at the keyboard), a tool that would ask for permission is refused unless
your settings or `allowed_tools` allow it. Start narrow (read-only tools) and widen as you trust it.
