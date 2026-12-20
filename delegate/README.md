# delegate (Claude Code skill)

Claude plans and decides. Two cheaper models do the labor through their own CLIs, in the same working directory. Who does what is in SKILL.md.

| alias | CLI | model id (models.json) |
|---|---|---|
| deepseek | `opencode run` | opencode-go/deepseek-v4.1-flash |
| gemini | `agy -p` (Antigravity) | gemini-helium (slug auto-matched via `agy models`) |

## Install

macOS/Linux: `cp -r delegate ~/.claude/skills/delegate`
Windows (PowerShell): `Copy-Item -Recurse .\delegate $HOME\.claude\skills\delegate`

Then, from your shell (on Windows, Git Bash, the shell Claude Code uses):

    ~/.claude/skills/delegate/scripts/delegate doctor          # CLIs present, flags supported, ids resolve
    ~/.claude/skills/delegate/scripts/delegate doctor --live   # one trivial call per worker (a few tokens each)

Requires bash and Python 3.8+ (stdlib only; the `scripts/delegate` launcher tries `python3`, `python`, then `py -3`, and skips the Microsoft Store stub) and whichever worker CLIs you want, already logged in. On Linux, if a copy lost the executable bit, run `chmod +x scripts/delegate` (git stores it mode 755). Workers whose CLI is missing are simply left out of the table Claude sees. Keep the scripts LF-terminated (not CRLF) or bash will choke on the launcher.

The skill sets no `allowed-tools`, so it neither restricts nor pre-approves anything. If Claude Code asks before each delegate call, add this to `permissions.allow` in `~/.claude/settings.json`:

    "Bash(\"<skill dir>/scripts/delegate\" *)"

`<skill dir>` is the absolute folder the skill is installed in, spelled as it appears in the command Claude Code asks you to approve.


## What Claude passes vs. what the script adds

Claude passes: model, effort, role (build/test/review/browse/media), optionally tools (read/write/exec) and `-C DIR`, and the task text on stdin. The worker's directory is `-C` if given, else the directory the command was launched from, which is Claude's own working directory (Claude Code's Bash tool starts the script there). The output header echoes it as `cwd=`.
The script adds: the worker rules (no git changes, verify by running, take the conservative reading), the role's report format, a pointer to CLAUDE.md/AGENTS.md, and, for a review without a shell, a file holding `git status` and `git diff`; then it extracts the report block from the worker's output.

Tool levels map per CLI:

| tools | opencode | agy |
|---|---|---|
| read | `--agent delegate-read` (read, grep, glob only) | `--settings` deny `write_file(*)`, `command(*)` |
| write | `--agent delegate-write` (no shell, no subagents) | `--mode accept-edits`, deny `command(*)` |
| exec | default agent | `--dangerously-skip-permissions` |

The two opencode agents are written by the wrapper to `~/.config/opencode/agents/delegate-{read,write}.md` when first needed (and rewritten if edited). opencode 2.x ignores permission environment variables sent to its background service, and `agy --mode plan` allows file writes, which is why neither is used. Checked live on 2026-12-05 (opencode 2.4.5, agy 1.5.25). agy's browser and MCP tools are not covered by these deny rules.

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
| deepseek (`opencode`) | `sessionID` in the first `--format json` event | `opencode run -s ID` |
| gemini (`agy`) | `conversation_id` in the first `--output-format stream-json` event | `agy --conversation ID` |

Both CLIs run in JSON output modes, which the wrapper parses back into plain text (if no JSON is recognised it falls back to the raw output, and the run is just not resumable). `delegate doctor` warns if a CLI lacks the flags resume needs.

## Steer

A worker that is working can be sent a message, for new information or a new goal that cannot wait for a fresh worker. The wrapper prints `[delegate] started run=ID ...` on stderr as soon as a run begins (a background call shows it in its output):

    ~/.claude/skills/delegate/scripts/delegate steer RUN_ID [--now] [--wait SECS] [-f FILE] [--force] <<'EOF'
    what changed and what to do about it
    EOF

| | default delivery | `--now` |
|---|---|---|
| deepseek (`opencode`) | live: `opencode api session.prompt` with `delivery: steer` | `session.interrupt`, kill, then `opencode run -s` with the message |
| gemini (`agy`) | interrupt and resume (agy queues a message behind the running turn) | same |

How it works: `delegate steer` writes the message into `~/.claude/delegate/runs/RUNID.steer/`; the `delegate run`/`resume` process that owns the worker polls that inbox, delivers the message, and acknowledges it; `steer` prints the acknowledgement. The owner keeps a heartbeat file (`RUNID.hb`), so `steer` and `runs` can tell a running worker from a run whose delegate process died (`lost`). A message is limited to three per run and, when it needs a restart, to the turn limit; both lifted by `--force`. SKILL.md, "Steer", gives the rule for when to use it, and `references/steering.md` the mechanics, the evidence and the pitfalls.

The wrapper stops an opencode worker through the service API (`opencode api session.interrupt`) when it kills it, because opencode's agent loop survives the death of `opencode run`. A delegate process that receives SIGTERM/SIGINT stops its worker too.

## Maintenance

- New model version: edit `models.json` (`id`, and `match` for agy). Nothing else changes.
- Raw logs (prompt, the worker's own text, stdout, stderr) per turn (if agy retries after an empty reply, the log holds the last attempt only) and one small run record per run (`RUNID.json`: model, effort, tools, directory, session id, turns, outcome, state, steers): `~/.claude/delegate/runs/`, mode 0600, pruned after 14 days. Steering adds `RUNID.steer/` (the messages and their acknowledgements) and, while a run is active, `RUNID.hb`.
- Offline tests with fake CLIs: `python3 tests/test_delegate.py` (use `python` on a Windows machine without `python3`; POSIX only, so on Windows run it inside WSL).