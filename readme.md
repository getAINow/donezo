<img src="images/logo.png" width="72" align="right" alt="">

# Donezo

Run a team of coding agents on your own machine and stay in charge of it. You talk to one
director; it splits the job across sub-agents in their own git worktrees, and nothing counts as
done until an independent verifier has seen it work.

It drives the Claude Code and Antigravity (Gemini) CLIs you already have, so each provider keeps
its own login and subscription.

[Install](#2-install-donezo) · [Report a bug](../../issues/new) · [Documentation](https://getainow.github.io/donezo/)

![Agents tab: a director and its agents, one terminal, the signal map and what waits on you](documentation/images/agents.png)

## How it works

1. **Start a director** for a git repo (the New agent dialog can set one up). It is the one agent
   you talk to.
2. **It splits the work** and hands each unit to a sub-agent with
   `spawn_subagent(playbook, brief, done_when)`. Code is written in a worktree on branch
   `orch/<id>`; your checkout is never touched.
3. **A fresh verifier checks `done_when`**: a command and its output, a flow in the running app.
   FAIL goes back to the builder with findings; PASS tells the director which branch to merge.
4. **You step in only when needed.** Approvals and failed checks land in one inbox.

For a job you repeat, a director can also define a **workflow**: an ordered list of roles. Each
role works like a director, handing its work to sub-agents that a verifier checks.

## Features

**Agents**
- Live terminals for Claude Code and Antigravity, with model and reasoning effort per agent.
  Gemini models are read from `agy models`, so new ones show up on their own.
- **Agents** tab: one agent's terminal fills the main area and a list on the right switches
  between agents. Terminals that are not shown keep running. A signal map shows who is messaging
  whom and what waits for your approval.
- Agents hand work to each other with `send_signal`; every run is queued, capped and logged.
- Role playbooks that fill themselves in from the project, and an Update playbook button that
  refreshes one from the current template without losing your changes.
- A VS Code style editor with Vim modes on every agent's project, with Source Control across all its git repos. Nothing to install.
  It opens beside the agent's terminal, with a draggable divider.
- Workspaces (isolated folders and agents) in groups. One shows at a time; Ctrl/⌘K opens any.
- Guard rails: approval gate, ping-pong and daily caps, kill switch, one prompt at a time per
  agent, reachable from your own machine only by default.

**Director and sub-agents**
- Playbooks: `feature`, `bugfix` (reproduce first), `refactor` (record behaviour first),
  `investigate` (read-only).
- A verdict is tied to the commit that was checked; a verifier that edits files has its verdict
  thrown away. Repeated FAILs stop at a cap and tell the director.
- **Workflows**: a director defines an ordered list of roles, each with one job and its own
  playbook. A role does no hands-on work: it hands units to sub-agents, a verifier checks each,
  and it merges what passed. A failed role is retried once, a role can send work back to an
  earlier role once, and a stopped run resumes from any step.
- **Team** tab: a pipeline board (Building → Verifying → Passed / Failed) with each sub-agent's
  step, verdict and diff; the director's decision log; who may message whom; the model and effort each task ran at;
  your workflows and their runs; **Reflect**, which turns failed runs into a playbook change you
  approve.
- Sub-agents run Claude Sonnet 5.6 or Opus 5.6, picked per task by the director (by default low
  and medium effort run Sonnet, high and xhigh run Opus). Verifiers always run Opus 5.6. A FAIL
  steps the builder's effort up one level (to xhigh at most).

![Team tab: sub-agents by stage and the director's decisions](documentation/images/team.png)

**Staying in control**
- **Home** inbox: every message waiting for approval, every failed check and every waiting
  proposal across workspaces, with Approve / Deny in place. Only today's items show; older ones are
  behind Show older.
- **Activity**: one timeline of messages and runs, with live transcripts.
- **Ctrl/⌘K**: jump to any agent or workspace, or run any action.

![Home: what needs you and what is running](documentation/images/home.png)

## Setup

### 1. Install a provider CLI

At least one, installed and logged in:

| CLI | Install |
|---|---|
| Claude Code | [code.claude.com/docs](https://code.claude.com/docs/en/quickstart#native-install-recommended) |
| Antigravity CLI | [antigravity.google/docs/cli](https://antigravity.google/docs/cli/reference) — the `agy` command |

### 2. Install Donezo

One line downloads Donezo into `~/donezo`, installs what it needs inside that folder and adds **Donezo**
to your apps. If Python or Git is missing, it stops and shows the command that installs it.

**Windows**, in PowerShell:

```powershell
irm https://raw.githubusercontent.com/getAINow/donezo/master/install.ps1 | iex
```

**macOS and Linux**, in a terminal:

```bash
curl -fsSL https://raw.githubusercontent.com/getAINow/donezo/master/install.sh | sh
```

Then open **Donezo** from the Start menu, Spotlight or your app menu, or type `donezo`. Prefer to read it first?
[install.sh](install.sh) and [install.ps1](install.ps1): download, read, then run the file.
When you switch to another app or workspace, a small floating window keeps one agent's terminal on top. To turn it off, use
**Floating window on/off** in the **Donezo** menu.
On a server, end the line with `| DONEZO_NO_DESKTOP=1 sh` to leave out the window and the app menu entry.

<details>
<summary>Install by hand</summary>

Donezo runs from source, with Python 3.10 or newer.

**Windows.** In PowerShell, install Python (`winget install Python.Python.3.12`) and Git
(`winget install Git.Git`), then open a new PowerShell window so both are found:

```powershell
git clone https://github.com/getAINow/donezo.git
cd donezo
py -3.12 -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt -r requirements-desktop.txt
python donezo_app.py --install-shortcut
```

If PowerShell refuses to run `Activate.ps1`, run `Set-ExecutionPolicy -Scope Process RemoteSigned`
and try again.

**macOS.** The `python3` built into macOS is 3.9, which is too old. Use Homebrew's:

```bash
brew install python@3.12 git
git clone https://github.com/getAINow/donezo.git
cd donezo
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt -r requirements-desktop.txt
python donezo_app.py --install-shortcut
```

**Linux** (Debian, Ubuntu). Use the system Python, not Anaconda's, or the window cannot draw:

```bash
sudo apt install python3 python3-venv git
git clone https://github.com/getAINow/donezo.git
cd donezo
/usr/bin/python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt -r requirements-desktop.txt
python donezo_app.py --install-shortcut
```

To run only the server, `python session_orchestrator.py serve`, then open <http://localhost:8992>.
</details>

To remove it, run `donezo --remove-shortcut`, then delete the folder.

### 3. Connect the agents' tools

In the dashboard, open **Settings › Connections** and press **Connect** next to `signal`. It
carries messaging between agents and the director's team tools (`spawn_subagent`,
`submit_verdict`, `record_decision`…). Agents already running pick it up after a restart.

Or by hand, once per CLI:

```bash
claude mcp add --transport http --scope user signal http://127.0.0.1:8992/signal/mcp
agy mcp add signal http://127.0.0.1:8992/signal/mcp
```

### 4. Settings

Put these in a `.env` file next to `session_orchestrator.py`:

| Variable | Default | When to set it |
|---|---|---|
| `ORCH_PORT` | `8992` | Port 8992 is taken |
| `CLAUDE_BIN` / `ORCH_AGY_BIN` | `claude` / `agy` | The dashboard cannot find an installed CLI |
| `ORCH_HOST` | `127.0.0.1` | Only to reach it from another machine |
| `ORCH_NVIM_BIN` | empty (download) | The editor's Neovim download fails, or you want your own nvim 0.12+ |
| `ORCH_SUBAGENTS_MAX` | `4` | Active sub-agents per director |
| `ORCH_SUBTASK_MAX_ATTEMPTS` | `3` | Failed verifications before a sub-agent's work is marked failed |

> [!WARNING]
> Agents run shell commands with permissions bypassed, and there is no API key.
> `ORCH_HOST=0.0.0.0` hands that to everyone on your network.

### 5. Keep it running (optional)

Run it as your own user, never root. Replace the paths with where you cloned it.

<details>
<summary>Windows — Task Scheduler</summary>

```powershell
$dir = "$HOME\donezo"
Register-ScheduledTask -TaskName "Donezo" `
  -Action  (New-ScheduledTaskAction -Execute "$dir\.venv\Scripts\python.exe" `
               -Argument "session_orchestrator.py serve" -WorkingDirectory $dir) `
  -Trigger (New-ScheduledTaskTrigger -AtLogOn) `
  -Settings (New-ScheduledTaskSettingsSet -StartWhenAvailable `
               -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1))
```

Remove it with `Unregister-ScheduledTask -TaskName "Donezo"`.
</details>

<details>
<summary>macOS — launchd</summary>

```bash
cat > ~/Library/LaunchAgents/com.donezo.plist <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.donezo</string>
  <key>ProgramArguments</key><array>
    <string>$HOME/donezo/.venv/bin/python</string>
    <string>$HOME/donezo/session_orchestrator.py</string>
    <string>serve</string>
  </array>
  <key>WorkingDirectory</key><string>$HOME/donezo</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>$HOME/Library/Logs/donezo.log</string>
  <key>StandardErrorPath</key><string>$HOME/Library/Logs/donezo.err</string>
</dict></plist>
PLIST

launchctl load -w ~/Library/LaunchAgents/com.donezo.plist
```

Stop it with `launchctl unload -w ~/Library/LaunchAgents/com.donezo.plist`.
</details>

<details>
<summary>Linux — systemd user service</summary>

```bash
mkdir -p ~/.config/systemd/user
cat > ~/.config/systemd/user/donezo.service <<'UNIT'
[Unit]
Description=Donezo
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=%h/donezo
ExecStart=%h/donezo/.venv/bin/python %h/donezo/session_orchestrator.py serve
Environment=PYTHONUNBUFFERED=1
Restart=on-failure
RestartSec=3
TimeoutStopSec=15

[Install]
WantedBy=default.target
UNIT

systemctl --user daemon-reload
systemctl --user enable --now donezo
loginctl enable-linger "$USER"     # start at boot, not only when you log in
```

Logs: `journalctl --user -u donezo -f`.

The service can start before your login shell's `PATH` is loaded. Donezo also looks for the CLIs in
`~/.local/bin`, where their installers put them. If yours is somewhere else, set `CLAUDE_BIN` or
`ORCH_AGY_BIN` to its full path in `.env`.
</details>

### Update

Run the installer again, then restart Donezo. By hand, in the `donezo` folder with its virtual environment
active: `git pull`, then `pip install -r requirements.txt`, then restart.

## Development

`python verify.py` runs every `check_*.py` (CI runs the same command). Each check guards a bug
that would otherwise fail silently — add one with any change that could.

## License

MIT — see [LICENSE](LICENSE).
