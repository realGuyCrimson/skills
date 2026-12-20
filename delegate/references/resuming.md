# Resuming a worker

Read this before your first `delegate resume`. The decision rule is in SKILL.md; this file holds the evidence behind it, what each CLI does, and the pitfalls. Evidence was gathered on 2026-11-17 (vendor pages and papers through the web-research skill); the CLI behaviour was checked the same day against opencode 2.2.6 and agy 1.5.10.

## Why a fresh worker is the default

The evidence for "a long session makes the worker worse" is real but mixed, so the rule leans on four points, strongest first:

1. **History is mostly dead weight when the task can be re-briefed from disk.** The only direct fresh-versus-resumed test found is a 120-run experiment on DeepSeek V4.1 Flash and a model that is not a worker here (Sunny Code, Oct 2026; blog post, 3 repetitions per cell, one fixed 295K-442K-token history per round). The other model delivered 3/3 either way, but a fresh session took a median 2.7 minutes against 14.0 for a continued one. For DeepSeek, delivery was also 3/3 either way and continuing was faster (3.0 minutes against 6.8 fresh). Handing a fresh worker a short summary instead of the history was close for the other model and mixed for DeepSeek (bugfix checks passed 4/6 against 6/6 fresh).
2. **A worker that went wrong keeps its framing**, and its picture of files that may have changed since. That is the "context gravity" hypothesis; the same experiment did not demonstrate it, so treat it as a risk, not a measured effect.
3. **Very long contexts degrade retrieval and reasoning.** Chroma's "Context Rot" (July 2025, 18 models from four model families, Gemini among them, simple synthetic tasks) saw accuracy fall with input length in every experiment, faster with distractors. Anthropic's context-engineering and long-running-agent articles say the same of agent sessions and describe resets with a handoff as the fix. Long-document scores per worker are in the table below.
4. **Long trajectories compound errors regardless of context.** A 2026 study of nine models ("How Fast Do Agents Rot?", arXiv 2609.01660) found success decays geometrically with step count, and that bounding the context window made decay steeper, not shallower. A fresh context alone does not cure a brief that needs too many dependent steps; splitting the brief does.

Cost is **not** one of the reasons. Providers discount replayed history heavily while their cache is warm, so a resume made soon after an interruption is cheap. Two limits: a resume made after the provider's cache has expired pays full rate once for the replay (some caches live only minutes), and for very large histories (the 425K-token histories above) the repeated re-reads across a run's many steps still dominated the cost of the run. A typical interrupted worker is far smaller. If the workers run on subscriptions, what counts against your limits may differ; that was not checked.

## Long-context scores per worker

Raw scores by effort level, from the benchleader.com model pages (read 2026-12-19; gemini is Helium). AA-LCR: documents of 10K-100K tokens. MLCR: long medical records. n/p = not published there. DeepSeek is the 1214 build; its predecessor 1017 scored AA-LCR 82.7% and MLCR 26.7% at max, and AA-LCR has not been run on 1214.

| worker | window | AA-LCR v1.1 | MLCR |
|---|---|---|---|
| gemini | 1M, agy compacts at 512K | low n/p, medium n/p, high n/p, xhigh n/p | low n/p, medium n/p, high n/p, xhigh n/p |
| deepseek | 1M | low n/p, medium n/p, high n/p, max n/p | low n/p, medium n/p, high n/p, max 32.2% |

These are short-document tests at 10K-100K tokens. They say little about a worker that has been running for hours, and no independent test has measured recall across the 1M windows (for Helium, Google reports 86.8% on a 256K-1M graph-traversal test; vendor figure, and agy compacts halfway through that range). What heavy users of DeepSeek report (details in `delegate models deepseek`, field section):
- The one degeneration report is from the 1017 build: at about 488K prompt tokens it answered correctly, then wrote a long run of 'stop' phrases and fake harness markup, with the same shape one turn earlier.
- Artificial Analysis's long-horizon runs of 1214 used up the whole 1M in about 41% of Terminal-Bench-Science attempts because its harness never compacts; DeepSeek's own compacting run scores 46.5% against AA's 30.5%. Long-session benchmark scores therefore overstate how much context a real session needs and understate what compaction recovers.
- 1214 reads fewer tokens than 1017 for the same job (about 2x fewer in two independent tests), so a worker stays further from the ceiling. The 3.0 against 6.8 minute resume figure above was measured on an earlier build.

Practical reading: a delegate worker is a short run on a small brief, so neither ceiling matters often. If one grows past a few hundred K, restart it with a fresh brief; do not trust it to the window.

## Caching

Resume cost depends on the provider keeping the replayed history cached. DeepSeek's lifetime is unstated, and Gemini's implicit caching is not guaranteed (in probes of Gemini 4 Hydrogen on 2026-12-05, a resumed turn read about 37K tokens from cache, while a restart right after an interrupted first turn read none on its first step). Treat a resume as cheap only when it follows the interruption closely.

## When resuming does pay

A fresh worker can read the files a dead worker left, but not why it made them. Resume wins when the dead worker held something the disk does not: a long investigation with hypotheses already ruled out (a fresh worker repeats them), edits half-way through a change whose intent is not obvious from `git diff`, or output that was complete but missing only the report block. It also saves the worker re-orienting in the repository: DeepSeek finished in 3.0 minutes with its history against 6.8 without (earlier build than 1214).

It loses when the worker was off track (the wrong framing stays), when little was done (nothing is stranded), after the brief changed, and after a timeout where the better fix is a narrower brief.

When you start fresh instead, build the new brief from facts on disk (`git status`, `git diff --stat`, the failing command's output, the tail of the log), not from a prose recollection of what the dead worker was doing. Compact-Bench (arXiv 2610.31710) found LLM summaries keep at most 16% of the recurring details that mechanical extraction keeps (79%), and that summaries lost the progress needed to finish between 5% and 64% of the repairs a full history completed.

A usage limit interrupts at an arbitrary point and is not the worker's fault, but a resume only works once the quota resets. If you cannot wait, start fresh on another model: a session cannot move between CLIs.

## What the wrapper does

Every `delegate run` writes `~/.claude/delegate/runs/RUNID.json` (mode 0600, pruned after 14 days): model, effort, tools, role, directory, the CLI's session id, turn count, outcome. `delegate resume RUNID` loads it and re-invokes the same CLI session with the same model, effort, tool level and directory, passing your follow-up inside a short preamble (turn number, why the last turn ended, "check the disk before you rely on memory", the worker rules, the report format, "report on the whole task"). Tools cannot be widened on resume. The time limit (`-T`) defaults to 1500 seconds for `run` and `resume` alike.

Guards, each overridden by `--force`: a run that ended with a report is refused; a fourth turn is refused. Interrupted runs resume without the flag; that is not an endorsement, and the decision rule in SKILL.md still applies. A run that is still running is always refused (it already has a driver); to give it new information see `steering.md`. A steer that has to interrupt the worker (`--now`, or gemini, which takes nothing mid-run) is a resume made by the wrapper itself, so it adds a turn and counts against the same limit.

| worker | session id is | resume runs | notes |
|---|---|---|---|
| deepseek (`opencode`) | `sessionID` in the first `--format json` event | `opencode run -s ID` | First turn creates the session archived and titled `delegate-RUNID`. Replies are read from the `text` events. |
| gemini (`agy`) | `conversation_id` in the first `--output-format stream-json` event | `agy --conversation ID` | Replies come from the `result` event, falling back to the streamed text. Usage counters in the output are cumulative across turns. |

If a CLI never printed an id (a crash before startup), the header says `resumable=no` and `delegate resume` refuses.

## Pitfalls

- The wrapper refuses to resume a run it can see is running (a heartbeat file says so). A run shown as `lost` has a record that says running but no delegate process behind it; its worker may or may not still be alive (check the processes and `git status`), and nothing locks the session beyond that.
- The CLI keeps the session; the wrapper keeps the record. Either can be pruned first. A resume then fails with the CLI's own error (for example a conversation or session not found), which is the cue to start fresh.
- Between turns the tree may have changed (partial edits, other workers on other files). The preamble tells the worker to re-check, but check yourself before you decide.
- A resumed `FAILED` or `timeout` run resumes the same session again, and each interruption adds to its trajectory. After the first resume prefer fresh.

## Sources

- Sunny Code, "Handing off work: which session strategy works best?" (sunnycode.pro/blog/session-context) and its DEV Community write-up, Oct 2026.
- Chroma, "Context Rot" (trychroma.com/research/context-rot), July 2025.
- Anthropic: engineering/effective-context-engineering-for-ai-agents, engineering/effective-harnesses-for-long-running-agents, research/harness-design-long-running-apps.
- arXiv 2609.01660 "How Fast Do Agents Rot?"; arXiv 2610.31710 "Compact-Bench"; arXiv 2607.27283 "Benchmarking the Residual" (a position paper arguing that long-horizon failure should be separated from compounding errors before it is blamed on context).
- cachemeter.dev (a third-party reading of Google's docs, source of the implicit-caching terms).
- benchleader.com model pages (long-context scores, read 2026-12-19).
- blog.google, "Introducing Gemini Helium", 2026-12-18 (the graph-traversal figure).
- Artificial Analysis AA-LCR and MLCR, as carried by those pages.
