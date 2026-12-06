# Briefing cheap workers

Workers are capable but literal and context-poor. They have your repo and its CLAUDE.md/AGENTS.md; they do not have your plan, your reasoning, or the conversation. Everything you know that they need must be in the brief, as pointers where possible.

## Brief anatomy (build)

```
GOAL: one or two sentences: the user-visible outcome.
CONTEXT: file paths to read first (src/foo.ts, docs/design.md#auth), existing functions to reuse by name.
DO: numbered concrete steps or requirements. One decision per line.
DON'T: files/areas out of scope; approaches ruled out and why in a clause.
DONE WHEN: executable criteria, e.g. `npm test -- auth` passes; `curl localhost:3000/health` returns 200; new endpoint listed in docs/api.md.
```

## Rules that matter most for small models

- One feature per call. If the plan has three independent parts, make three briefs.
- Reference, do not paste: name paths and symbols. Paste only what does not exist on disk (a decision, a spec fragment, an error you saw).
- Make acceptance executable. "Works correctly" is not checkable; a command and its expected result is.
- State the stopping condition and what to do when stuck: "if the migration cannot run, report blocked with the error; do not rewrite the schema."
- Put the facts it cannot infer in the brief: API shapes, version quirks, naming conventions you want, the decision you already made.
- Say what exists already so it does not rebuild it ("reuse `formatMoney` in lib/money.ts").
- Positive instruction first, prohibitions second and few. No pleading, no capital-letter shouting.
- Give one short example when the output has a shape (a function signature, a test naming pattern, a log line).
- Ordering: task first, reference material after.

## Test briefs (role test)

Give the angle, the target, and how to run things. Angles worth separating: spec conformance (does it do what the plan said), adversarial inputs (empty, huge, malformed, unicode, boundary), state and ordering (repeat calls, concurrency, partial failure), regression (existing suite plus neighbors), end-to-end run of the real feature. Tell the tester what is already known-good so it does not retest it. Remind it that a failure needs a minimal repro command.

```
TARGET: the new /invoices export in src/api/export.ts (see git diff HEAD~1).
ANGLE: adversarial inputs and partial failure.
RUN: npm test -- export; start the server with `npm run dev:test`.
KNOWN GOOD: happy-path unit tests in tests/export.test.ts already pass.
```

## Review briefs (role review)

Name what to look for (correctness against the plan, error handling, security-relevant input handling, dead code) and the scope (a diff range or file list). Reviewers report; you decide.

## Browser briefs (role browse)

Give the start URL, the steps or the facts to bring back, the shape of the result, and exactly which actions are allowed to change anything (default: none). Say which login it may rely on, and where to stop.

## Media briefs (role media)

Give each file's path and the questions to answer about it. Ask for timestamps (audio, video) or page numbers (PDF) when you will need to check a claim.

## Steer messages (to a worker that is still working)

The worker already has the brief and knows where it is in the task, so send only the change (see SKILL.md, Steer).
- Say what changed or what you found, and what to do about it, in one to three lines: "The config now lives in conf/app.toml, not config.yml: read that one and ignore the old file."
- Name paths and symbols. Do not resend the brief or the rules.
- If it replaces part of the task, say which part ("drop step 3"), so the worker does not do both.
- One instruction per message. Unrelated corrections are separate work: brief another worker.

## After the report

- STATUS partial or blocked: read OPEN and DEVIATIONS first; they are where the worker states its uncertainty.
- To iterate, send a fresh self-contained brief with the failing repro quoted. Each call starts a fresh worker with no memory of earlier calls, deliberately: a long session degrades. The exceptions are resuming a run that was interrupted before its report (see SKILL.md, Resume) and steering a worker that is still running (see SKILL.md, Steer).
