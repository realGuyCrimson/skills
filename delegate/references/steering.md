# Steering a running worker

Read this before your first `delegate steer`. The decision rule is in SKILL.md; this file holds how each worker receives a message, what was verified, and the edge cases. Everything below was checked on 2026-11-17 against opencode 2.2.6 and agy 1.5.10, by probing each CLI directly and then through the wrapper on Windows.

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
| deepseek-flash (`opencode`) | live | `opencode api session.prompt --param sessionID=ID --data '{"text": ..., "delivery": "steer"}'` against opencode's background service; the worker takes it at its next step (`"queue"` would park it until the loop ends). | nothing | `opencode api session.interrupt`, kill the client, resume (`opencode run -s ID`) |
| gemini (`agy`) | interrupt and resume | agy accepts stream-json input but queues a message behind the running turn: in the probe the turn finished with the old answer and the message ran afterwards as a second turn. That is not a steer. | the step in progress | same as the default |

"Next step" means after the tool call the worker is in. A message sent while a ten-minute test run is executing waits for that run; use `--now` when it cannot wait. An interrupted step is killed (its process group, and for opencode the service session as well); the resumed worker is told that a step may have been cut off half-way and to check the disk. In two of the live tests the resumed worker re-ran steps it had already done, to be safe.

A restart is a resume: it starts a new worker process (a fresh `-T`), adds a turn, and falls under the turn limit and the guidance in `resuming.md`. A live message adds one short message to the context and no turn.

## What was verified

- Probes of each CLI (a four-step task with 7-8 second steps, a message after the first step). opencode: a second `opencode run -s ID` and the API `session.prompt` with `delivery: steer` both reached the running loop at the next step; `session.interrupt` stopped it. agy: queued, as above.
- Through the wrapper on Windows, same task, "result.txt must say BETA, not ALPHA" sent mid-run: deepseek-flash live, deepseek-flash `--now`, and a Gemini model by restart. All wrote BETA and said in their report that they had received the steer. One run per path, trivial task: it shows the paths work, not how reliably a worker obeys. The gemini restart path was repeated on Gemini 4 Hydrogen on 2026-12-05 with the same result.
- A worker can ignore a message. In the first probe a worker at low effort was sent a plain "use BETA in your final reply" and still answered ALPHA. The wrapper's framing and the request to acknowledge it in the report exist because of that; read the report for the acknowledgement.
- 45 offline tests with fake CLIs cover the protocol, each CLI's path, the limits, the late and lost cases and termination (`tests/test_delegate.py`).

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
