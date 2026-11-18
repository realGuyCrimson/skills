# delegate (Claude Code skill)

Claude plans, reviews and gates quality. Cheaper models do the labor through their own CLIs, in the same working directory.

| alias | CLI | model id (models.json) |
|---|---|---|
| haiku | `claude -p` | claude-haiku-5-5 |
| gemini-flash | `agy -p` (Antigravity) | gemini-3.8-flash (slug auto-matched via `agy models`) |
| deepseek-flash | `opencode run` | opencode-go/deepseek-v4.1-flash |
| gpt-sol | `codex exec` | gpt-6.1-sol |

## Install

macOS/Linux: `cp -r delegate ~/.claude/skills/delegate`
Windows (PowerShell): `Copy-Item -Recurse .\delegate $HOME\.claude\skills\delegate`

Then, from Git Bash (the shell Claude Code uses on Windows):

    ~/.claude/skills/delegate/scripts/delegate doctor          # CLIs present, flags supported, ids resolve
    ~/.claude/skills/delegate/scripts/delegate doctor --live   # one trivial call per worker (a few tokens each)

Requires Python 3.8+ (stdlib only; the `scripts/delegate` launcher tries `python3`, `python`, then `py -3`, and skips the Microsoft Store stub) and whichever worker CLIs you want, already logged in. Workers whose CLI is missing are simply left out of the table Claude sees. Keep the scripts LF-terminated (not CRLF) or bash will choke on the launcher.

The skill sets no `allowed-tools`, so it neither restricts nor pre-approves anything. If Claude Code asks before each delegate call, add this to `permissions.allow` in `~/.claude/settings.json`:

    "Bash(~/.claude/skills/delegate/scripts/delegate *)"


## What Claude passes vs. what the script adds

Claude passes: model, effort, role (build/test/review), optionally tools (read/write/exec) and `-C DIR`, and the task text on stdin. The worker's directory is `-C` if given, else the directory the command was launched from, which is Claude's own working directory (Claude Code's Bash tool starts the script there). The output header echoes it as `cwd=`.
The script adds: the worker rules (no git changes, verify by running, take the conservative reading), the role's report format, a pointer to CLAUDE.md/AGENTS.md for non-Claude CLIs, then extracts the report block from the worker's output.

Tool levels map per CLI:

| tools | claude | codex | opencode (OPENCODE_PERMISSION) | agy |
|---|---|---|---|---|
| read | `--tools Read,Grep,Glob` | `-s read-only` | edit deny, bash deny | `--mode plan` |
| write | + Edit,Write, acceptEdits | `-s workspace-write` | edit allow, bash deny | `--mode accept-edits` |
| exec | + Bash allowed | workspace-write + network | edit allow, bash allow | `--dangerously-skip-permissions` |

Workers run unattended with real file and shell access in your working directory. `exec` on agy skips all permission prompts.

## Resume

Every run prints `run=ID turn=N` in its header and leaves a record, so a worker that was cut off before its report (timeout, usage limit, crash) can be continued instead of redone:

    ~/.claude/skills/delegate/scripts/delegate resume RUN_ID [-T SECS] [-f FILE] [--force] <<'EOF'
    short follow-up
    EOF
    ~/.claude/skills/delegate/scripts/delegate runs [-n N]     # recent runs and whether each can be resumed

A resume continues the same CLI session with the same model, effort, tool level and directory. Fresh workers are still the default, because held history is mostly dead weight and can carry a wrong framing (SKILL.md, "Resume", gives the rule; `references/resuming.md` holds the evidence). The wrapper enforces two guards, both lifted by `--force`: a run that already ended with a report is refused, and so is a fourth turn.

| | session id taken from | resume runs |
|---|---|---|
| haiku (`claude`) | chosen by the wrapper (`--session-id`) | `claude -p --resume ID` |
| gpt-sol (`codex`) | `session id:` line in the stderr header | `codex exec resume ID` (sandbox via `-c sandbox_mode`) |
| deepseek-flash (`opencode`) | `sessionID` in the first `--format json` event | `opencode run -s ID` |
| gemini-flash (`agy`) | `conversation_id` in the first `--output-format stream-json` event | `agy --conversation ID` |

Side effects of making this possible: Claude worker transcripts are now kept (named `delegate-RUNID`) where they used to be skipped with `--no-session-persistence`; opencode and agy now run in JSON output modes, which the wrapper parses back into plain text (if no JSON is recognised it falls back to the raw output, and the run is just not resumable). `delegate doctor` warns if a CLI lacks the flags resume needs.

## Steer

A worker that is working can be sent a message, for new information or a new goal that cannot wait for a fresh worker. The wrapper prints `[delegate] started run=ID ...` on stderr as soon as a run begins (a background call shows it in its output):

    ~/.claude/skills/delegate/scripts/delegate steer RUN_ID [--now] [--wait SECS] [-f FILE] [--force] <<'EOF'
    what changed and what to do about it
    EOF

| | default delivery | `--now` |
|---|---|---|
| haiku (`claude`) | live: stdin is stream-json and stays open, so the message is injected after the tool call in progress | kill, then `claude -p --resume` with the message |
| deepseek-flash (`opencode`) | live: `opencode api session.prompt` with `delivery: steer` | `session.interrupt`, kill, then `opencode run -s` with the message |
| gpt-sol (`codex`) | interrupt and resume (`codex exec` takes nothing mid-run) | same |
| gemini-flash (`agy`) | interrupt and resume (agy queues a message behind the running turn) | same |

How it works: `delegate steer` writes the message into `~/.claude/delegate/runs/RUNID.steer/`; the `delegate run`/`resume` process that owns the worker polls that inbox, delivers the message, and acknowledges it; `steer` prints the acknowledgement. The owner keeps a heartbeat file (`RUNID.hb`), so `steer` and `runs` can tell a running worker from a run whose delegate process died (`lost`). A message is limited to three per run and, when it needs a restart, to the turn limit; both lifted by `--force`. SKILL.md, "Steer", gives the rule for when to use it, and `references/steering.md` the mechanics, the evidence and the pitfalls.

Side effects: `claude -p` now runs with streaming input and output (`--input-format stream-json --output-format stream-json --verbose --replay-user-messages`), parsed back into text; if the installed `claude` lacks those flags it falls back to the old plain-text mode and steering restarts the worker. The wrapper now stops an opencode worker through the service API (`opencode api session.interrupt`) when it kills it, because opencode's agent loop survives the death of `opencode run` (before this a timed-out opencode worker kept working). A delegate process that receives SIGTERM/SIGINT stops its worker too.

## Maintenance

- New model version: edit `models.json` (`id`, and `match` for agy). Nothing else changes.
- Raw logs (prompt, the worker's own text, stdout, stderr) per turn (if agy retries after an empty reply, the log holds the last attempt only) and one small run record per run (`RUNID.json`: model, effort, tools, directory, session id, turns, outcome, state, steers): `~/.claude/delegate/runs/`, mode 0600, pruned after 14 days. Steering adds `RUNID.steer/` (the messages and their acknowledgements) and, while a run is active, `RUNID.hb`.
- Offline tests with fake CLIs: `python3 tests/test_delegate.py` (POSIX only: on Windows run it inside WSL).