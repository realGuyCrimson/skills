# Architecture and adapter contract (for whoever edits the code)

`web-intel` (professional: extraction, enrichment, leads, monitoring, datasets, scholarly and regulatory data) is a
standalone skill. It runs `scripts/wi.py`, keeps its engine in `scripts/wscore/`, and keeps its own `.env` (the keys)
and `.state.json` (credit pauses).

```
web-intel/
  .env  .env.example                 real keys (never committed) + the template of key names (tracked)
  .state.json                        credit pauses (never committed)
  scripts/wi.py                      thin entry point (puts scripts/ on sys.path and calls wintel.commands.main)
  scripts/wscore/core.py             config, state, HTTP, errors, helpers, chain runner, output helpers
  scripts/wscore/registry.py         builds OPS / JOBS / KEYLESS_OPS / USAGE from the p_ modules
  scripts/wscore/p_<provider>.py     one module per provider: the base adapters (loaded by wscore.registry)
  scripts/wscore/testing.py          offline test helpers (FakeHTTP)
  scripts/wintel/registry.py         builds OPS / JOBS from the i_ modules, holds PRO_CHAINS
  scripts/wintel/commands.py         professional cmd_* functions + argparse parser + main
  scripts/wintel/cmd_*.py            command groups: extract, entities, social, watch, data
  scripts/wintel/i_<provider>.py     one module per provider: professional adapters
  scripts/wintel/output.py           shared result/printing helpers
  scripts/tests/                     pytest suite for the professional side
```

## Rules for provider modules

1. A provider module defines adapter functions and exports them in `CAPS = {op_name: function}`. The registry builds the dispatch tables from `CAPS`; nothing else needs editing to add an adapter.
2. `from wscore.core import *` (or `from .core import *` inside wscore) gives every helper, including the private ones (`_cap`, `_err_text`, `_domain`). Do not edit `core.py`, `registry.py` or `wi.py` as a drive-by. Python 3.12, standard library only.
3. Network: use `api(provider, method, url, body=..., params=..., timeout=..., headers={extra}, bearer=bool)` for keyed calls (it adds the provider's auth header). Use `http_json(...)` directly for keyless calls. Both honour dry-run mode (`WS_DRY_RUN=1` prints the request, with secrets redacted, and exits 0 before sending anything).
4. Errors: raise `ProviderError(kind, message, status=None)`. Kinds: `nokey`, `exhausted` (out of credits: the provider is paused), `auth`, `forbidden`, `rate`, `http`, `network`, `timeout`, `empty` (no results or no content), `blocked` (bot wall), `unsupported` (this provider cannot do this particular request; the chain moves on). Never raise bare exceptions for expected conditions. For jobs that outlive `--max-wait` call `poll(...)`, which raises `JobPending(handle, status)`.
5. Optional CLI inputs arrive on the args object `a` (argparse Namespace). Read every optional field with `getattr(a, "name", None)`, never `a.name`: the command layer may not define it for every command, and tests build the object by hand.
6. Warnings that change what the user should believe (a filter silently relaxed, results capped, a deprecated parameter, a cost the user did not ask for) go to `NOTES.append("...")`; they are printed once under the result header.
7. Cost safety. The base adapters (`p_*`): never start a call that can cost more than about 5 cents without an explicit flag from the user (an explicit `--effort`, `--budget`, or an environment variable the docs already name); default to the cheapest mode. Professional adapters (`i_*`) are paid actions the user asked for by name: they default to the cheapest tier that can do the job, must never exceed `a.max_cost` when it is set (refuse with `ProviderError("unsupported", ...)` rather than round the cap up), must not start per-row or per-minute billing without `a.num` (rows) or a cap, and the `wi` command layer estimates the total and requires `--yes` above $0.50. Put the cost in the `mode` string or a NOTE when it is known.
   - Id and path hygiene: any id or handle that goes into a URL path (monitor id, run id, job id) must match `^[A-Za-z0-9_.:-]+$` and be `urllib.parse.quote`d; reject anything else with `ProviderError("unsupported", ...)`.
   - Variable per-URL prices (Firecrawl provider-routed URLs, priced by `i_firecrawl.firecrawl_routed_url`) must be included in the pre-run estimate and the `max_cost` check; `wi extract` prices each routed URL at the documented upper bound + 4 for JSON and emits a NOTE per routed URL. `wi extract` also drops later fallback providers whose full-run estimate exceeds the allowance (`--max-cost` when given, otherwise $0.50 unless `--yes`) and emits a NOTE naming each dropped provider.
   - Privacy flags (`--zdr`, `--redact-pii`) are honoured only by Firecrawl: `wi extract` (both flags) and `wi parse` (`--redact-pii`) restrict the provider order to Firecrawl alone under those flags and die with a clear message before any request if Firecrawl is excluded or unavailable (missing key or paused); they never fall back to a provider that ignores the flags. `--zdr`/`--redact-pii` are refused on provider-routed URLs before any request.
   - Adapters never call `die()` or `parse_when()` directly on user input (both exit the process): wrap `parse_when` and convert `SystemExit` into `ProviderError("unsupported", ...)`.
8. Keep adapters small and pure: build the body, call, parse, return. No printing (except NOTES), no `sys.exit`.

## Module-level exports

| name | where | meaning |
|---|---|---|
| `CAPS = {op: fn}` | every module | the adapters, see the op table below |
| `JOBS = {"prefix": (op, finisher)}` | modules with async jobs | `finisher(id, max_wait)` finishes a job; job handles are `"<prefix>:<id>"` and `wi job <handle>` calls it |
| `CANCEL = {"prefix": fn}` | optional | `fn(id) -> str` cancels a running job; `wi job --cancel` calls it |
| `KEYLESS = {op: fn}` | optional, p_ modules | adapter used instead of the keyed one when the key is missing or the account is paused for credits (the provider's anonymous endpoint, with its own limits) |
| `usage() -> list[str]` | optional, p_/i_ modules | live account figures, one line each (plan, balance, credits left, rate limits); `wi usage` prints them. Return `[]` and raise nothing when unsupported |

## Professional ops (`i_<provider>.py`, run by `wi`)

| op | signature | returns |
|---|---|---|
| `extract` | `fn(url, a)` | the extracted JSON (object); `a.schema`, `a.prompt` |
| `parse` | `fn(path, a)` | `{"content","title"}` for a local PDF/DOCX/XLSX/HTML file |
| `brand` | `fn(a)` | brand object; `a.domain` |
| `company` | `fn(a)` | `{"records": [normalized company dict], "mode": str}`; `a.action` is "search" (`a.query`, `a.filters` dict, `a.num`) or "enrich" (`a.domain` or `a.name`). Normalized keys when known: name, domain, description, industry, hq (country, city), employees, founded, revenue, funding, socials (dict), emails, phones, tech, sources |
| `people` | `fn(a)` | `{"records": [person dict], "mode"}`; `a.action` "search" (`a.query`, `a.filters` with title, company, location, seniority; `a.num`) or "enrich" (`a.linkedin_url`, `a.email`, or `a.name` + `a.company`). Monid people search falls back to `/free/people/search-by-description` (180 s timeout) for a free-text query of at least 3 words when LinkedIn search is empty and no title/company/location filter is set; the description is truncated to 500 chars with a note. Person keys: name, title, company, domain, location, linkedin, email, emails, phones, sources |
| `social` | `fn(a)` | `{"results": [...], "mode"}`; Monid `sft` only: `a.platform`, `a.action`, `a.target`, `a.num`, `a.params` dict; platforms/actions and per-endpoint limits live in `i_monid.SOCIAL_MAP` / `_ENDPOINT_FIELDS` and `cmd_social.SOCIAL_ACTIONS` |
| `leads` | `fn(a)` | `{"rows": [{column: value, "_sources": [urls]}], "columns": [...], "mode"}`; async, may raise `JobPending`; inputs `a.query` (the ideal-customer description), `a.columns` (list of `{"name","description","type"}`), `a.num` (target rows), `a.exclude` (names or domains), `a.max_cost` (USD cap) |
| `enrich` | `fn(row, columns, a)` | `{column: value, "_confidence"?: .., "_sources"?: [..]}` for one input row (a dict); `columns` as in `leads` |
| `enrich_batch` | `fn(rows, columns, a)` | list of dicts like `enrich`, same order as `rows`; for providers with a native batch/group API |
| `monitor` | `fn(action, a)` | `action` is create, list, get, delete, events or run; `a.target` (URL or search query), `a.schedule` (cron or plain words), `a.goal` (what counts as a change), `a.webhook`, `a.id`, `a.since`; returns `{"id","status","target","schedule","events": [..]}` or a list of those. Exa: `a.target` holding whitespace-separated HTTP(S) URLs creates a URL monitor (`type: "url"`, 1-100 unique URLs, <=2048 chars each, `a.goal` -> `instructions` <=4096, `a.schema` -> `outputSchema`, `a.webhook` required public HTTPS); `wi monitor create` restricts a target of several whitespace-separated URLs to Exa only (die if Exa is excluded or unavailable) and refuses mixed URL/text targets before any provider request; duplicates are dropped with a note; `list` sends `type=all`; URL `events` include `hasChange`, `content`, `diff`, `error`, `statusCode`, `fetchedAt`, `previousFetchedAt` and fetch remaining results via `/runs/{runId}` when `hasMore` |
| `dataset` | `fn(action, a)` | create, list, get, rows, delete for provider datasets (TinySet); `a.query`, `a.columns`, `a.num`, `a.id` |
| `scholar` | `fn(a)` | `{"results": [{"title","authors","year","venue","citations","abstract","url","pdf_url","doi","snippet"}], "mode"}`; `a.query`, `a.num`, `a.since`, `a.until`, `a.authors`, `a.sort` |
| `scholar_read` | `fn(identifier, a)` | `{"title","content","passages"?}`; identifier is a DOI, arXiv id, PMID or URL |
| `decide` | `fn(a)` | `{"decision": value or object, "probabilities"?: {option: p}, "reasoning"?, "citations": [{"title","url"}], "mode"}`; `a.question`, `a.options` (list) or `a.schema` |
| `connector` | `fn(a)` | `{"results": [object], "mode"}`; `a.source` (pubmed, clinicaltrials, chembl, biorxiv, npi, cms, alexandria tools, ...), `a.query`, `a.params` dict |
| `versions` | `fn(a)` | `{"snapshots": [{"url","timestamp","archive_url"?}], "mode"}` or the page text as it stood at `a.as_of` (Time Machine) |

`i_` modules may also export `JOBS`, and `usage()` (shown by `wi usage`).

## The engine and the professional layer

`scripts/wscore/` is the engine: `core.py` holds config, state, HTTP, errors, helpers, `DEFAULT_CHAINS` and
`run_chain`; `registry.py` builds `OPS`/`JOBS`/`KEYLESS_OPS`/`USAGE` from the `p_<provider>.py` modules. The `p_*`
modules are the base adapters: `wi status` and `wi usage` list every provider the engine knows. The professional side
is `scripts/wintel/`: its `registry.py` loads the `i_<provider>.py` modules and adds `PRO_CHAINS` to `DEFAULT_CHAINS`,
and `wi` commands run through `wscore.core.run_chain`.

## Chains

`DEFAULT_CHAINS` (core) holds the base orders; `wintel.registry.PRO_CHAINS` adds the professional ones. Override
any order in `.env` with `WS_CHAIN_<OP>=a,b,c` (e.g. `WS_CHAIN_COMPANY=context,exa`). A chain lists only providers that
have a `CAPS` entry for the op; others are reported as `unsupported` and skipped.

## State and keys

`wscore.core.STATE_FILE` is `web-intel/.state.json` (it resolves to the skill directory that holds this engine). Credit
pauses written by `wi` live there, and `wscore.core.ENV_FILE` is `web-intel/.env`, which holds this skill's keys. Neither
file is shared with anything else, and neither is committed.

## Testing

- Offline: run `python3 -m pytest tests -q` from `web-intel/scripts` (on Windows without `python3`, use `python`; on Ubuntu/Debian install pytest with `sudo apt install python3-pytest` if missing). `wscore.testing.FakeHTTP` replaces `http_json`, so a test can assert the exact request body an adapter builds and feed it canned replies; an unmatched request fails the test. Name files `test_p_<provider>.py` or `test_i_<provider>.py`.
- Request check without code: `WS_DRY_RUN=1 python3 web-intel/scripts/wi.py company search "x" -n 1` prints the request and exits.
- Static check: `python3 -m pyflakes <file>` (on Ubuntu/Debian install with `sudo apt install python3-pyflakes`, or `pip install pyflakes`). The star imports make it report "may be undefined, or defined from star imports" for every helper; those are expected when the name exists in `wscore.core`. Any other message is a bug.
- Live calls cost real money on the owner's accounts. Budget: at most a handful of calls per provider, each well under 5 cents, only to confirm a response shape that the docs leave unclear. Never run research, agent, monitor-creation, dataset or ultra/max-tier calls live. Delete anything a live test creates.
