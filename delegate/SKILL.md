---
name: delegate
description: Hand well-specified bulk work (feature implementation after planning, writing/running tests from several angles, mechanical refactors, research sweeps) to cheaper worker models (Haiku 5.5, Gemini Flash, DeepSeek Flash, GPT Sol) through their native CLIs, while you plan, review and gate quality. Use once a plan exists and the next step is labor, not judgment.
---

# Delegate

You orchestrate: plan, specify, decide. Workers do the labor. A worker runs in your current working directory and inherits the project's own instructions, so your prompt is the task only: no project background, no pasted files, no report-format instructions (the wrapper adds the worker contract and the report format).

Once per session, see what is available (installed workers, their effort levels, context windows):

```
~/.claude/skills/delegate/scripts/delegate models --brief
```

## Call

```
~/.claude/skills/delegate/scripts/delegate run -m MODEL -e EFFORT -r ROLE [-t TOOLS] [-C DIR] [-T SECS] <<'EOF'
<task brief>
EOF
```

- `-r build` (default; tools exec) implements a feature end to end. `test` (exec) attacks it without touching source. `review` (read) reports findings only.
- `-t read|write|exec` overrides the role's tools. Grant the least that works.
- `-C DIR` sets the worker's directory. Default is the directory you are in now, which is almost always right; the header of the output echoes it as `cwd=`.
- `-T SECS` is the worker's own time limit: default 1500 (25 minutes), the same for `run` and `resume`, and it applies to each worker process (a resume, or a steer that restarts the worker, gets a fresh limit). A worker that reaches it is killed and the header says `FAILED rc=124`. It is separate from the roughly 10-minute limit on foreground Bash calls below.
- Output is one report block under a header that carries `run=ID turn=N`. A `NO-REPORT-BLOCK` or `FAILED` header means the run ended without a report: read the log path it prints or run `~/.claude/skills/delegate/scripts/delegate doctor`, then choose between resuming and a fresh worker (see Resume); do not retry blindly.
- As soon as a run starts, the wrapper prints `[delegate] started run=ID ...` on stderr. In a background call that line is in the call's output while the worker is still working, and it is how you get the id to steer it (see Steer).
- Foreground calls die at about 10 minutes. For long tasks or parallel workers, issue the calls with Bash `run_in_background` and collect results as they finish. A foreground call blocks you until the worker is done, so you cannot steer it.

Before your first delegation in a session, read `~/.claude/skills/delegate/references/prompting.md` (short). For a model you have not used yet, `~/.claude/skills/delegate/scripts/delegate models ALIAS` prints its quirks and benchmarks.

## Effort
`low` mechanical or fully specified edits, running a known command. `medium` standard feature work and test writing. `high` ambiguous bugs, adversarial testing, tricky logic. `xhigh`/`max` are the deepest reasoning settings; published results are not monotonic in effort (GPT-6.1 Sol, DeepSWE v1.1: 75.2% at high, 71.9% at max).

Note: User recommends `high` setting for everything in general.

## Loop
1. Plan it yourself. Cut the work into standalone briefs, each ending in checkable acceptance criteria.
2. Delegate the implementation. Parallel writers only on disjoint files.
3. Delegate the testing: one to three `test` workers in parallel, each on a different angle, ideally a different model family than the implementer.
4. Trust the reports. Decide from them: ship, or plan the fix and delegate it again with the failing repro quoted. Tiny fixes you may just do yourself.

## Resume

A fresh worker is the default; resuming is the exception you must be able to justify. What the evidence supports (numbers and sources: `~/.claude/skills/delegate/references/resuming.md`):
- History is mostly dead weight when the task can be re-briefed from disk. In the one direct test on two of these workers (Sol, DeepSeek Flash; 300-440K-token histories) a fresh session delivered as completely as a resumed one, and Sol took 2.7 minutes against 14.
- A worker that went wrong keeps its wrong framing, and a picture of files that may have changed since.
- Very long contexts degrade retrieval and reasoning, and long trajectories compound errors. Under about 100K tokens all four workers score within about six points of the best models on long-document reasoning, so this bites sessions that ran long.
- Cost is not a reason: providers discount replayed history heavily while their cache is warm (it can expire within minutes).

Resuming has a real benefit as well: the worker skips re-orienting (DeepSeek finished in 3.0 minutes with its history, 6.8 without).

```
~/.claude/skills/delegate/scripts/delegate resume RUN_ID [-T SECS] [-f FILE] <<'EOF'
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

Steering sends a message to a worker that is working right now. It is for one situation: something changed or turned up after you started the worker, the worker should act on it now, and letting it finish first would waste its work. Examples: a requirement changed, you found the approach cannot work, the file it is building on is being replaced, a new goal that belongs to the same task, an instruction to stop. Details, per-CLI mechanics and evidence: `~/.claude/skills/delegate/references/steering.md`.

```
~/.claude/skills/delegate/scripts/delegate steer RUN_ID [--now] <<'EOF'
<what changed and what to do about it: one to three lines>
EOF
```

`RUN_ID` is on the `started run=...` line of the background call's output; `delegate runs` lists the running ones. The reply says how the message was delivered.
- Default: the worker reads it at its next step, and nothing it did is lost. haiku and deepseek-flash take it live. gpt-sol and gemini-flash cannot take anything mid-run, so the wrapper interrupts them and resumes their session with the message: the step in progress is cut off and the resume counts as a turn.
- `--now` interrupts the step in progress on any worker and resumes its session with the message. Use it when the step under way is wrong, harmful or long (a destructive command, a ten-minute test run that no longer matters), and to make a worker stop ("stop and write your report with what you have").

Do not steer when:
- The information can wait. Let the worker finish, then brief a fresh worker with it.
- It is separate work. Start another worker.
- The worker is off track, looping, or misread the task. Steering adds to the context that went wrong: stop it and start fresh. Same when the change is big enough that the original brief no longer describes the task.

A steer is a request, not a guarantee. The wrapper marks the message as overriding the earlier instructions and asks the worker to say in its report that it received it and what it did about it: look for that line (DEVIATIONS or OPEN) in the report, and treat a missing line as "not applied". In one early probe, a Haiku worker at low effort ignored a mid-run message that carried no such framing.

Limits: a worker takes three messages per run, and a steer that restarts the worker counts against the turn limit. The wrapper refuses past either (`--force` overrides), and a run that needs more correction than that was briefed wrongly: start fresh. A message to a worker that has already finished is refused, or reported as not applied if the worker finished while it was in flight (`steer-undelivered=N` in the header); in either case pass the information on in a fresh brief.

Never delegate planning, architecture, security-sensitive decisions, or destructive operations.
