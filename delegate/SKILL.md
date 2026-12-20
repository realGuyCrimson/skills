---
name: delegate
description: Hand work to two cheaper worker models through their own CLIs, DeepSeek V4.1 Flash (OpenCode) and Gemini Helium (Antigravity), while you plan and decide. Use BEFORE you do any of these yourself - implement an already-planned feature, make a bulk edit or mechanical refactor, write or run tests, review a worker's changes, drive a browser, or understand images, video, audio or PDFs. Also use when the user says delegate, worker, swarm, DeepSeek, Gemini, OpenCode or Antigravity. Not for web or social research (use web-research or last30days).
---

# Delegate

You orchestrate: plan, specify, decide. Workers do the labor. A worker runs in your current working directory and inherits the project's own instructions, so your prompt is the task only: no project background, no pasted files, no report-format instructions (the wrapper adds the worker contract and the report format).

## Who does what

The user's assignment. Follow it unless the user says otherwise.

| work | `-m` | `-r` | tools (from the role) |
|---|---|---|---|
| Implement a planned feature | deepseek | `build` | exec |
| Bulk edits, mechanical refactors | deepseek | `build` | exec |
| Write and run tests | deepseek and gemini | `test` | exec |
| Review DeepSeek's work | gemini | `review` | read |
| Browser tasks | deepseek | `browse` | exec |
| Understand images, video, audio, PDFs | gemini | `media` | read |

- DeepSeek is the workhorse. Split the work and run as many DeepSeek workers in parallel as it splits into, each in its own background call. Writers need disjoint files; test runs that share a port, database or build directory cannot overlap. Browser workers are the exception (see Browser).
- Research (web, social) is not delegated: use `web-research` or `last30days`.

Once per session, see what is available (installed workers, their effort levels, context windows):

```
"${CLAUDE_SKILL_DIR}/scripts/delegate" models --brief
```

## Call

```
"${CLAUDE_SKILL_DIR}/scripts/delegate" run -m MODEL -e EFFORT -r ROLE [-t TOOLS] [-C DIR] [-T SECS] <<'EOF'
<task brief>
EOF
```

- `-r` sets the job and the report format: `build` (default) implements end to end, `test` attacks it without touching source, `review` reports findings only, `browse` operates a browser, `media` reports what is in files.
- `-t read|write|exec` overrides the role's tools. Grant the least that works. `read` blocks file writes and shell commands; `write` edits files but runs no commands; `exec` is unrestricted, so a "do not modify" in a role is then only an instruction.
- `-C DIR` sets the worker's directory. Default is the directory you are in now, which is almost always right; the header of the output echoes it as `cwd=`.
- `-T SECS` is the worker's own time limit: default 1500 (25 minutes), the same for `run` and `resume`, and it applies to each worker process (a resume, or a steer that restarts the worker, gets a fresh limit). A worker that reaches it is killed and the header says `FAILED rc=124`. It is separate from the roughly 10-minute limit on foreground Bash calls below.
- Output is one report block under a header that carries `run=ID turn=N`. A `NO-REPORT-BLOCK` or `FAILED` header means the run ended without a report: read the log path it prints or run `"${CLAUDE_SKILL_DIR}/scripts/delegate" doctor`, then choose between resuming and a fresh worker (see Resume); do not retry blindly.
- As soon as a run starts, the wrapper prints `[delegate] started run=ID ...` on stderr. In a background call that line is in the call's output while the worker is still working, and it is how you get the id to steer it (see Steer).
- Foreground calls die at about 10 minutes. For long tasks or parallel workers, issue the calls with Bash `run_in_background` and collect results as they finish. A foreground call blocks you until the worker is done, so you cannot steer it.

Before your first delegation in a session, read `${CLAUDE_SKILL_DIR}/references/prompting.md` (short). Before you choose an effort, run `"${CLAUDE_SKILL_DIR}/scripts/delegate" models ALIAS`: it prints what reviewers and heavy users report (weigh that above the scores), raw scores per effort level with the same benchmarks for both models, and the CLI's quirks.

## Effort
`low` mechanical or fully specified edits, running a known command. `medium` standard feature work and test writing. `high` ambiguous bugs, adversarial testing, tricky logic. `xhigh`/`max` are the deepest reasoning settings; published scores do not always rise with effort (see `models ALIAS`). On gemini, give any task that runs commands `medium` or higher: its terminal scores collapse at `low`.

Note: User recommends `high` setting for everything in general.

## Loop
1. Plan it yourself. Cut the work into standalone briefs, each ending in checkable acceptance criteria.
2. DeepSeek implements. Parallel writers only on disjoint files.
3. Gemini reviews what DeepSeek did (`-r review`). In a git repository the wrapper hands a read-only reviewer the uncommitted `git status` and `git diff`; for committed work, or a review that has to run something, name the range and pass `-t exec`.
4. DeepSeek and Gemini write and run tests (`-r test`), each on a different angle.
5. Trust the reports. Decide from them: ship, or plan the fix and give DeepSeek a fresh brief with the failing repro quoted. Tiny fixes you may just do yourself.

## Browser
`-r browse` tells the worker to use the `browser-use` skill (`browser-harness`) that OpenCode has installed. It needs a Chrome the harness can drive (its setup sets `BU_CDP_URL` or the harness's own browser config; do not assume a fixed port). Check with `browser-harness --doctor`; if no browser answers (for example on a headless Linux box with no Chrome running), say so to the user.
- One browser worker at a time: they share one browser connection and its current tab.
- DeepSeek 1214 completes browser and computer-use tasks but slowly (one detailed review saw 29-30 minute runs, about half of it thinking). Give `-r browse` a larger `-T` than the 1500 s default, for example `-T 2700`, and a narrow goal.
- The browser may be signed in as the user. The brief states the exact actions allowed; purchases, messages, posts, deletions and submissions only when the user asked for them.

## Media
Name the files in the brief by path (`-r media`), with the questions to answer. Files outside the working directory work too. Checked with small files only, all answered correctly: a PNG, a PDF, a WAV recording and an MP4 with speech (2026-12-05, Gemini 4 Hydrogen, low effort), and a brief on-screen error in a 12 s video (2026-12-19, Helium, high). Long or large files were not tried.

## Resume

A fresh worker is the default; resuming is the exception you must be able to justify. What the evidence supports (numbers and sources: `${CLAUDE_SKILL_DIR}/references/resuming.md`):
- History is mostly dead weight when the task can be re-briefed from disk. In the one direct test (DeepSeek Flash and a model that is not a worker here; 300-440K-token histories) delivery was 3/3 either way for both; that other model was much faster fresh (2.7 minutes against 14), DeepSeek faster resumed (3.0 against 6.8; measured on an earlier build than 1214).
- A worker that went wrong keeps its wrong framing, and a picture of files that may have changed since.
- Very long contexts degrade retrieval and reasoning, and long trajectories compound errors. Long-document scores per worker are in `references/resuming.md`.
- Cost is not a reason: providers discount replayed history heavily while their cache is warm (it can expire within minutes).

Resuming has a real benefit as well: the worker skips re-orienting.

```
"${CLAUDE_SKILL_DIR}/scripts/delegate" resume RUN_ID [-T SECS] [-f FILE] <<'EOF'
<short follow-up, not a new brief>
EOF
```

It continues the same worker session: same model, effort, tools and directory, none of which can be changed. `RUN_ID` is the `run=` in every header; `delegate runs` lists recent runs and whether each can be resumed.

Resume only when the header says `resumable=yes` and one of these holds:
- `NO-REPORT-BLOCK` and the raw tail shows the work is finished: ask only for the report (or just use the tail). This is the cheapest case.
- The run was cut off by something outside the worker (usage limit, crash, network, timeout) and real progress is stranded in its context: a long investigation with ruled-out hypotheses, or a half-done multi-file change you cannot judge from `git diff`. Look at `git status`, `git diff --stat` and the log first. An early crash or limit hit is the best case. A run that ran to its time limit has a long trajectory: resume only if the stranded progress is substantial.

Start fresh, with a new brief that says what is already done and what failed, in every other case. Build that brief from facts on disk (`git status`, `git diff --stat`, the failing command's output, the log tail), not from a prose recollection of what the worker was doing: summaries lose the progress needed to finish.
- The run finished with a report, even STATUS partial or blocked. Iterate with a fresh brief that quotes the failing repro. The wrapper refuses to resume a finished run unless you pass `--force`.
- The worker looped, drifted from the brief or misread it (resuming keeps that framing in its context), the spec changed, or little was done.
- It has been resumed once already. The wrapper stops after two resumes; `--force` overrides.
- It timed out without substantial stranded progress. The brief was probably too big: split it.
- Usage limit and you cannot wait for the reset, or you want a different model: a session cannot move between models.

The follow-up is one to three lines (what to skip, what to finish first); the worker already has the brief. Its report covers the whole task, not just the last turn. A run that is still working cannot be resumed (a session has one driver at a time): steer it instead.

## Steer

Steering sends a message to a worker that is working right now. It is for one situation: something changed or turned up after you started the worker, the worker should act on it now, and letting it finish first would waste its work. Examples: a requirement changed, you found the approach cannot work, the file it is building on is being replaced, a new goal that belongs to the same task, an instruction to stop. Details, per-CLI mechanics and evidence: `${CLAUDE_SKILL_DIR}/references/steering.md`.

```
"${CLAUDE_SKILL_DIR}/scripts/delegate" steer RUN_ID [--now] <<'EOF'
<what changed and what to do about it: one to three lines>
EOF
```

`RUN_ID` is on the `started run=...` line of the background call's output; `delegate runs` lists the running ones. The reply says how the message was delivered.
- Default: the worker reads it at its next step, and nothing it did is lost. deepseek takes it live. gemini cannot take anything mid-run, so the wrapper interrupts it and resumes its session with the message: the step in progress is cut off and the resume counts as a turn.
- `--now` interrupts the step in progress on any worker and resumes its session with the message. Use it when the step under way is wrong, harmful or long (a destructive command, a ten-minute test run that no longer matters), and to make a worker stop ("stop and write your report with what you have").

Do not steer when:
- The information can wait. Let the worker finish, then brief a fresh worker with it.
- It is separate work. Start another worker.
- The worker is off track, looping, or misread the task. Steering adds to the context that went wrong: stop it and start fresh. Same when the change is big enough that the original brief no longer describes the task.

A steer is a request, not a guarantee. The wrapper marks the message as overriding the earlier instructions and asks the worker to say in its report that it received it and what it did about it: look for that line (DEVIATIONS or OPEN) in the report, and treat a missing line as "not applied". In one early probe, a worker at low effort ignored a mid-run message that carried no such framing.

Limits: a worker takes three messages per run, and a steer that restarts the worker counts against the turn limit. The wrapper refuses past either (`--force` overrides), and a run that needs more correction than that was briefed wrongly: start fresh. A message to a worker that has already finished is refused, or reported as not applied if the worker finished while it was in flight (`steer-undelivered=N` in the header); in either case pass the information on in a fresh brief.

Never delegate planning, architecture, security-sensitive decisions, or destructive operations.
