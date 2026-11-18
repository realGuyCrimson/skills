# Resuming a worker

Read this before your first `delegate resume`. The decision rule is in SKILL.md; this file holds the evidence behind it, what each CLI does, and the pitfalls. Evidence was gathered on 2026-11-17 (vendor pages and papers through the web-research skill); the CLI behaviour was checked the same day against claude 2.1.312, codex 0.169.0, opencode 2.2.6 and agy 1.5.10.

## Why a fresh worker is the default

The evidence for "a long session makes the worker worse" is real but mixed, so the rule leans on four points, strongest first:

1. **History is mostly dead weight when the task can be re-briefed from disk.** The only direct fresh-versus-resumed test on these workers is a 120-run experiment on gpt-6.1-sol and DeepSeek V4.1 Flash (Sunny Code, Oct 2026; blog post, 3 repetitions per cell, one fixed 295K-442K-token history per round). Sol delivered 3/3 either way, but a fresh session took a median 2.7 minutes against 14.0 for a continued one. For DeepSeek, delivery was also 3/3 either way and continuing was faster (3.0 minutes against 6.8 fresh). Handing a fresh worker a short summary instead of the history was close for Sol and mixed for DeepSeek (bugfix checks passed 4/6 against 6/6 fresh).
2. **A worker that went wrong keeps its framing**, and its picture of files that may have changed since. That is the "context gravity" hypothesis; the same experiment did not demonstrate it, so treat it as a risk, not a measured effect.
3. **Very long contexts degrade retrieval and reasoning.** Chroma's "Context Rot" (July 2025, 18 models from the Claude, GPT, Gemini and Qwen families, simple synthetic tasks) saw accuracy fall with input length in every experiment, faster with distractors. Anthropic's context-engineering and long-running-agent articles say the same of agent sessions and describe resets with a handoff as the fix. The effect is much smaller at the sizes a delegated worker usually reaches: on AA-LCR (documents of 10K-100K tokens, Artificial Analysis) all four workers score 82.7-84% against a best of 88.7% among the models listed.
4. **Long trajectories compound errors regardless of context.** A 2026 study of nine models ("How Fast Do Agents Rot?", arXiv 2609.01660) found success decays geometrically with step count, and that bounding the context window made decay steeper, not shallower. A fresh context alone does not cure a brief that needs too many dependent steps; splitting the brief does.

Cost is **not** one of the reasons. All four providers discount replayed history heavily while their cache is warm, so a resume made soon after an interruption is cheap. Two limits: a resume made after the provider's cache has expired pays full rate once for the replay (Haiku's cache lives only minutes), and for very large histories (the 425K-token Sol histories above) the repeated re-reads across a run's many steps still dominated the cost of the run. A typical interrupted worker is far smaller. If the workers run on subscriptions, what counts against your limits may differ; that was not checked.

## What the vendors and benchmarks say about each worker

| worker | window | vendor-published | independent |
|---|---|---|---|
| haiku (Haiku 5.5) | 1M | System card: ProgramBench (long-context agentic coding, episodes up to the full 1M window) 82.0%, against Sonnet 5.5 79.7% and Opus 5.5 91.2%; no breakdown by length. Docs state generally that recall degrades as the window fills. Haiku 5.5 gets no injected token-budget tags, so it cannot see how full its window is. | AA-LCR 82.7% (max effort). |
| gemini-flash (3.8 Flash) | 1M | Model card lists long-context among the evaluated areas and the methodology PDF says GDM-MRCR v2 is reported (128K cumulative), but the scores could not be extracted from either page's text. Known limitation: "occasional slowness or timeout issues". | AA-LCR 84% (medium). Context Arena has no entry for it; the sibling Gemini 3.7 Flash (high) scores 88.6% on MRCR 8-needle at 128K and 63.5% at 1M. |
| deepseek-flash (V4.1 Flash) | 1M | Technical report: only LongBench-V2 for the base model (45.2). The one retrieval curve DeepSeek publishes is for a different model, V4-Pro-Max: MRCR 8-needle above 0.82 through 256K and 0.59 at 1M. | AA-LCR 84% (max), 82.7% for the 1017 build. The sibling V4 Flash 0731 (max) scores 62.9% on Context Arena's MRCR 8-needle at 128K, against 88.6% for Gemini 3.7 Flash (high) and 92.4% for GPT-5.6 Sol (max). A separate study found DeepSeek-Flash damaged the most task progress when used as a summariser (Compact-Bench). |
| gpt-sol (GPT-6.1 Sol) | 1.05M (922K max input) | Announcement and model page: no long-context scores. | AA-LCR 84% (low effort). The sibling GPT-5.6 Sol (max) scores 92.4% on MRCR 8-needle at 128K. |

MRCR is a retrieval stress test, not agent work, and siblings are not the workers: read those rows as a hint about where retrieval gets weaker, not as a ranking. Not readable or not found: Gemini's MRCR numbers, any V4.1 Flash or Sol long-context curve, and per-length breakdowns of ProgramBench. No page carried a measured resumed-session quality drop for any worker.

## Caching

Resume cost depends on the provider keeping the replayed history cached. Lifetimes differ: Haiku's lasts minutes (so it can expire while you read the log and decide), Sol's about half an hour, DeepSeek's is unstated, and Gemini's implicit caching is not guaranteed (a probe of a resumed agy turn showed no cache reads). Treat a resume as cheap only when it follows the interruption closely.

## When resuming does pay

A fresh worker can read the files a dead worker left, but not why it made them. Resume wins when the dead worker held something the disk does not: a long investigation with hypotheses already ruled out (a fresh worker repeats them), edits half-way through a change whose intent is not obvious from `git diff`, or output that was complete but missing only the report block. It also saves the worker re-orienting in the repository: DeepSeek finished in 3.0 minutes with its history against 6.8 without.

It loses when the worker was off track (the wrong framing stays), when little was done (nothing is stranded), after the brief changed, and after a timeout where the better fix is a narrower brief.

When you start fresh instead, build the new brief from facts on disk (`git status`, `git diff --stat`, the failing command's output, the tail of the log), not from a prose recollection of what the dead worker was doing. Compact-Bench (arXiv 2610.31710) found LLM summaries keep at most 16% of the recurring details that mechanical extraction keeps (79%), and that summaries lost the progress needed to finish between 5% and 64% of the repairs a full history completed.

A usage limit interrupts at an arbitrary point and is not the worker's fault, but a resume only works once the quota resets. If you cannot wait, start fresh on another model: a session cannot move between CLIs.

## What the wrapper does

Every `delegate run` writes `~/.claude/delegate/runs/RUNID.json` (mode 0600, pruned after 14 days): model, effort, tools, role, directory, the CLI's session id, turn count, outcome. `delegate resume RUNID` loads it and re-invokes the same CLI session with the same model, effort, tool level and directory, passing your follow-up inside a short preamble (turn number, why the last turn ended, "check the disk before you rely on memory", the worker rules, the report format, "report on the whole task"). Tools cannot be widened on resume. The time limit (`-T`) defaults to 1500 seconds for `run` and `resume` alike.

Guards, each overridden by `--force`: a run that ended with a report is refused; a fourth turn is refused. Interrupted runs resume without the flag; that is not an endorsement, and the decision rule in SKILL.md still applies. A run that is still running is always refused (it already has a driver); to give it new information see `steering.md`. A steer that has to interrupt the worker (`--now`, or gpt-sol and gemini-flash, which take nothing mid-run) is a resume made by the wrapper itself, so it adds a turn and counts against the same limit.

| worker | session id is | resume runs | notes |
|---|---|---|---|
| haiku (`claude`) | chosen by the wrapper with `--session-id`, so it is known even if the run is killed | `claude -p --resume ID` plus the same model, effort and tool flags | Transcripts persist (they used to be skipped with `--no-session-persistence`) and are named `delegate-RUNID`. `doctor --live` still runs ephemeral. |
| gpt-sol (`codex`) | the `session id:` line in the stderr header, printed before any work | `codex exec resume ID -m ... -c sandbox_mode=...` | `exec resume` has no `-s`, so the sandbox goes through config. Checked: a resume honours it (read-only blocks writes, workspace-write allows them). |
| deepseek-flash (`opencode`) | `sessionID` in the first `--format json` event | `opencode run -s ID` | First turn creates the session archived and titled `delegate-RUNID`. Replies are read from the `text` events. |
| gemini-flash (`agy`) | `conversation_id` in the first `--output-format stream-json` event | `agy --conversation ID` | Replies come from the `result` event, falling back to the streamed text. Usage counters in the output are cumulative across turns. |

If a CLI never printed an id (a crash before startup), the header says `resumable=no` and `delegate resume` refuses.

## Pitfalls

- The wrapper refuses to resume a run it can see is running (a heartbeat file says so). A run shown as `lost` has a record that says running but no delegate process behind it; its worker may or may not still be alive (check the processes and `git status`), and nothing locks the session beyond that.
- The CLI keeps the session; the wrapper keeps the record. Either can be pruned first. A resume then fails with the CLI's own error (for example "No conversation found"), which is the cue to start fresh.
- Between turns the tree may have changed (partial edits, other workers on other files). The preamble tells the worker to re-check, but check yourself before you decide.
- A resumed `FAILED` or `timeout` run resumes the same session again, and each interruption adds to its trajectory. After the first resume prefer fresh.

## Sources

- Sunny Code, "Handing off work: which session strategy works best?" (sunnycode.pro/blog/session-context) and its DEV Community write-up, Oct 2026.
- Chroma, "Context Rot" (trychroma.com/research/context-rot), July 2025.
- Anthropic: engineering/effective-context-engineering-for-ai-agents, engineering/effective-harnesses-for-long-running-agents, research/harness-design-long-running-apps.
- arXiv 2609.01660 "How Fast Do Agents Rot?"; arXiv 2610.31710 "Compact-Bench"; arXiv 2607.27283 "Benchmarking the Residual" (a position paper arguing that long-horizon failure should be separated from compounding errors before it is blamed on context).
- Claude Haiku 5.5 system card (via assets.claude.com, section 8.7); platform.claude.com prompt-caching docs.
- OpenAI: developers.openai.com prompt-caching guide; the GPT-6.1 Sol announcement and model page.
- deepmind.google Gemini 3.8 Flash model card and evaluation-methodology PDF; cachemeter.dev (a third-party reading of Google's docs, source of the implicit-caching terms).
- DeepSeek-V4.1-Flash technical report (huggingface.co); huggingface.co/blog/deepseekv4.
- Artificial Analysis AA-LCR (as imported by benchmarklist.com, 2026-10-29); contextarena.ai MRCR v2 8-needle.
