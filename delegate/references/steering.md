# Steering a running worker

Read this before your first `delegate steer`. The decision rule is in SKILL.md; this file holds how each worker receives a message, what was verified, and the edge cases. Everything below was checked on 2026-11-17 against claude 2.1.312, codex 0.169.0, opencode 2.2.6 and agy 1.5.10, by probing each CLI directly and then through the wrapper on Windows.

## How a message gets to a worker

`delegate steer RUN_ID` does not talk to the worker. The `delegate run` (or `resume`) process that started it owns the worker process and polls an inbox a few times a second: `steer` drops `NNN.msg` into `~/.claude/delegate/runs/RUNID.steer/`, the owner delivers it, and writes `NNN.ack` saying how (live, restart, late, refused). `steer` waits up to 30 seconds (`--wait`) for that acknowledgement and prints it. The owner touches `RUNID.hb` every second; a record that says `running` with a heartbeat older than 20 seconds is shown as `lost` (its delegate process was killed), and a message to it is refused.

Exit codes of `steer`: 0 delivered; 1 not applied (late, or the worker could not take it); 2 refused before sending (not running, limits, empty message); 3 queued but not confirmed within `--wait`.

What the worker receives, live or in the resumed prompt:

> STEER #N FROM THE ORCHESTRATOR: new information arrived while you were working. It overrides the earlier instructions wherever they conflict; everything else in the task stands, including the worker rules and the report format. Apply it from your next step. Do not restart or redo finished work unless the message requires it, and do not answer this message separately: carry on with the task. In your report, say that you received this steer and what you did about it.
>
> (your message)

## Per worker

| worker | default delivery | mechanism | what is lost | `--now` |
|---|---|---|---|---|
| haiku (`claude`) | live | `claude -p` runs with `--input-format stream-json --output-format stream-json --verbose --replay-user-messages`. Stdin stays open; the message is written as one more user message and Claude Code injects it after the tool call in progress. The replayed user message in the output is the worker's acknowledgement. The wrapper closes stdin once the worker has answered everything it was sent, so it exits normally. | nothing | kill, resume (`claude -p --resume ID`) |
| deepseek-flash (`opencode`) | live | `opencode api session.prompt --param sessionID=ID --data '{"text": ..., "delivery": "steer"}'` against opencode's background service; the worker takes it at its next step (`"queue"` would park it until the loop ends). | nothing | `opencode api session.interrupt`, kill the client, resume (`opencode run -s ID`) |
| gpt-sol (`codex exec`) | interrupt and resume | `codex exec` reads its prompt once and takes nothing afterwards. | the step in progress | same as the default |
| gemini-flash (`agy`) | interrupt and resume | agy accepts stream-json input but queues a message behind the running turn: in the probe the turn finished with the old answer and the message ran afterwards as a second turn. That is not a steer. | the step in progress | same as the default |

"Next step" means after the tool call the worker is in. A message sent while a ten-minute test run is executing waits for that run; use `--now` when it cannot wait. An interrupted step is killed (its process group, and for opencode the service session as well); the resumed worker is told that a step may have been cut off half-way and to check the disk. In two of the live tests the resumed worker re-ran steps it had already done, to be safe.

A restart is a resume: it starts a new worker process (a fresh `-T`), adds a turn, and falls under the turn limit and the guidance in `resuming.md`. A live message adds one short message to the context and no turn.

Not used, on purpose: codex has `codex queue --thread ID --message ...` and an app-server `turn/steer` request. The first is meant for threads held by the app server and was not verified to reach a running `codex exec`; the second needs the app-server protocol in place of `codex exec`. Either could replace the restart for gpt-sol later. The gpt-sol path could not be run live on this date (the account's usage limit was reached until the next day); it is the same restart code the other three workers exercised live, and codex's own resume was run live earlier.

## What was verified

- Probes of each CLI (a four-step task with 7-8 second steps, a message after the first step). claude: a message sent while idle starts a second turn, one sent mid-turn is replayed (taken) right after the tool result and the turn carries on, with a single result. opencode: a second `opencode run -s ID` and the API `session.prompt` with `delivery: steer` both reached the running loop at the next step; `session.interrupt` stopped it. agy: queued, as above. codex: unavailable on the day.
- Through the wrapper on Windows, same task, "result.txt must say BETA, not ALPHA" sent mid-run: haiku live, deepseek-flash live, haiku `--now`, deepseek-flash `--now`, gemini-flash by restart. All five wrote BETA and said in their report that they had received the steer. One run per path, trivial task: it shows the paths work, not how reliably a worker obeys.
- A worker can ignore a message. In the first probe a Haiku worker at low effort was sent a plain "use BETA in your final reply" and still answered ALPHA. The wrapper's framing and the request to acknowledge it in the report exist because of that; read the report for the acknowledgement.
- 49 offline tests with fake CLIs cover the protocol, each CLI's path, the limits, the late and lost cases and termination (`tests/test_delegate.py`).

## A bug this work exposed, now fixed

With opencode 2.2.6 the agent loop lives in opencode's background service, not in `opencode run`. Killing the client does not stop the worker: after the wrapper's timeout kill, a worker still ran its next tool calls (both marker files it was told to write appeared, the last of them 8 to 16 seconds after the kill). The wrapper now calls `session.interrupt` after it kills an opencode worker (timeout, restart, termination signal). Checked live: with a 12 second limit and a worker told to write a file 25 seconds in, no file appeared. If `opencode api` is missing, `delegate doctor` says so and a timed-out opencode worker may keep running in the service.

## Pitfalls

- Steering needs the run id while the worker works: read the background call's output (the `started run=` line on stderr) or `delegate runs`. A foreground call blocks you, so there is nothing to steer from.
- A message to a run that is not running is refused, with a pointer to resume or a fresh brief. A message that arrives as the worker finishes is acknowledged `late`, and the header of the run says `steer-undelivered=N`.
- Messages are stored in plain text next to the run record (mode 0600, pruned after 14 days). Do not put secrets in them.
- On Windows the opencode CLI is an npm `.cmd` shim, and cmd.exe acts on `&`, `|`, `>` and `%VAR%` in the arguments it forwards: passing a message that contains them straight through the shim runs the text after the `&` as a command (checked with a harmless `echo`) and breaks the JSON. The wrapper therefore runs the `.exe` the shim points to and also writes those characters as JSON `\u` escapes, so the text arrives exactly as written (checked live with `&`, `|`, `>`, `^`, `%PATH%`, quotes, a Windows path, a newline and non-ASCII text). If the shim cannot be resolved, a message over about 6000 characters is refused.
- Two steers sent together are delivered in order. If one needs a restart (`--now`), the rest wait for the new process.
- Termination signals: if the delegate process gets SIGTERM or SIGINT it stops the worker too and records the run as failed (`rc=130`); the worker runs in its own process group, so it would otherwise outlive the wrapper. A delegate process killed without a chance to clean up (SIGKILL, a crash) leaves the run `lost`; check `git status` and the processes before you resume it.
- The record gets the session id as soon as the CLI announces it, so even a `lost` run can be resumed.
