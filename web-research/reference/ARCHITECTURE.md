# Architecture and adapter contract (for whoever edits the code)

One skill, one engine, one state file. `web-research` runs `scripts/ws.py`, which imports the `wscore` package next to it. The skill carries its own `.env` (the keys) and its own `.state.json` (credit pauses); nothing is shared with another tool.

```
web-research/
  .env  .state.json                  keys + credit pauses (never committed)
  scripts/ws.py                      thin entry point
  scripts/wscore/core.py             config, state, HTTP, errors, helpers, chain runner, output helpers
  scripts/wscore/registry.py         builds OPS / JOBS / KEYLESS_OPS / USAGE from the provider modules
  scripts/wscore/commands.py         cmd_* functions + argparse parser + main
  scripts/wscore/p_<provider>.py     one module per provider: adapters
  scripts/wscore/testing.py          offline test helpers (FakeHTTP)
  scripts/tests/                     pytest suite
```

## Rules for provider modules

1. A provider module defines adapter functions and exports them in `CAPS = {op_name: function}`. The registry builds the dispatch tables from `CAPS`; nothing else needs editing to add an adapter.
2. `from wscore.core import *` (or `from .core import *` inside wscore) gives every helper, including the private ones (`_cap`, `_err_text`, `_domain`). Do not edit `core.py`, `registry.py`, `commands.py` or `ws.py` unless that is your assignment; report what you need in OPEN. Python 3.12, standard library only.
3. Network: use `api(provider, method, url, body=..., params=..., timeout=..., headers={extra}, bearer=bool)` for keyed calls (it adds the provider's auth header). Use `http_json(...)` directly for keyless calls. Both honour dry-run mode (`WS_DRY_RUN=1` prints the request, with secrets redacted, and exits 0 before sending anything).
4. Errors: raise `ProviderError(kind, message, status=None, window_seconds=None)`. Kinds: `nokey`, `exhausted` (out of credits: the provider is paused; `window_seconds` is the allowance window for TinyFish Hobby search/fetch and sets the pause length), `auth`, `forbidden`, `rate`, `http`, `network`, `timeout`, `empty` (no results or no content), `blocked` (bot wall), `unsupported` (this provider cannot do this particular request; the chain moves on). Never raise bare exceptions for expected conditions. For jobs that outlive `--max-wait` call `poll(...)`, which raises `JobPending(handle, status)`.
5. Optional CLI inputs arrive on the args object `a` (argparse Namespace). Read every optional field with `getattr(a, "name", None)`, never `a.name`: the command layer may not define it for every command, and tests build the object by hand.
6. Warnings that change what the user should believe (a filter silently relaxed, results capped, a deprecated parameter, a cost the user did not ask for) go to `NOTES.append("...")`; they are printed once under the result header.
7. Cost safety. Never start a call that can cost more than about 5 cents without an explicit flag from the user (an explicit `--effort`, `--budget`, or an environment variable the docs already name); default to the cheapest mode. Put the cost in the `mode` string or a NOTE when it is known.
   - Id and path hygiene: any id or handle that goes into a URL path (monitor id, run id, job id) must match `^[A-Za-z0-9_.:-]+$` and be `urllib.parse.quote`d; reject anything else with `ProviderError("unsupported", ...)`.
   - Adapters never call `die()` or `parse_when()` directly on user input (both exit the process): wrap `parse_when` and convert `SystemExit` into `ProviderError("unsupported", ...)`.
8. Keep adapters small and pure: build the body, call, parse, return. No printing (except NOTES), no `sys.exit`.

## Module-level exports

| name | where | meaning |
|---|---|---|
| `CAPS = {op: fn}` | every module | the adapters, see the op tables below |
| `JOBS = {"prefix": (op, finisher)}` | modules with async jobs | `finisher(id, max_wait)` finishes a job; job handles are `"<prefix>:<id>"` and `ws job <handle>` calls it |
| `CANCEL = {"prefix": fn}` | optional | `fn(id) -> str` cancels a running job; `ws job --cancel` calls it |
| `KEYLESS = {op: fn}` | optional, p_ modules | adapter used instead of the keyed one when the key is missing or the account is paused for credits (the provider's anonymous endpoint, with its own limits) |
| `usage() -> list[str]` | optional, p_ modules | live account figures, one line each (plan, balance, credits left, rate limits); `ws status --usage` prints them. Return `[]` and raise nothing when unsupported |

## Ops (`p_<provider>.py`, run by `ws`)

Existing, with their current signatures and result shapes:

| op | signature | returns |
|---|---|---|
| `search` | `fn(a)` | `{"results": [{"title","url","date","author"?,"extra"?,"snippet"}], "mode": str, "synthesis": str?}`; `a.type` is web, news, code, papers, people or company |
| `fetch` | `fn(url, a)` | `{"url","title","content","answer"?,"passages"?: [str]}` |
| `similar` | `fn(a)` | like search |
| `answer` | `fn(a)` | `{"answer": str or object, "citations": [{"title","url"}], "partial"?}` |
| `map` | `fn(a)` | `[{"url","title"?}]` |
| `crawl` | `fn(a)` | `[{"url","title","content"}]`; may raise `JobPending` |
| `agent` | `fn(url, goal, a)` | `{"result": ..., "run": id, "recording"?, "partial"?}`; each adapter applies `a.schema` itself |
| `research` | `fn(a)` | `{"text"?, "structured"?, "grounding"?, "partial"?, "stop"?}`; may raise `JobPending` |

New ops added in this round (each is a `CAPS` key; the command layer wires them):

| op | signature | returns |
|---|---|---|
| `search_images` | `fn(a)` | search shape plus `"image_url"` and `"extra"` (size, source page) |
| `search_podcasts` | `fn(a)` | search shape (episode, show, date, audio/page URL) |
| `search_law` | `fn(a)` | search shape; `a.jurisdiction`, `a.court` optional (firecrawl accepts US or US-* only and rejects the rest; exa appends them to the query text) |
| `places` | `fn(a)` | `{"results": [{"name","address","lat","lon","rating","phone","url","hours","extra","snippet"}], "mode"}`; input `a.query`, optional `a.near`, `a.lat`, `a.lon`, `a.num` |
| `shopping` | `fn(a)` | `{"results": [{"title","price","currency","merchant","url","image_url","rating","snippet"}], "mode"}` |
| `flights` | `fn(a)` | `{"results": [{"summary","price","currency","depart","arrive","duration","stops","airline","url"}], "mode"}`; input `a.origin`, `a.destination`, `a.depart`, `a.return_date`, `a.passengers`, `a.cabin` |
| `hotels` | `fn(a)` | `{"results": [{"name","address","price","currency","rating","url","snippet"}], "mode"}`; input `a.place`, `a.checkin`, `a.checkout`, `a.guests` |
| `rich` | `fn(a)` | `{"kind": "weather|stock|sports|...", "data": object, "text": str}`; Brave rich results for `a.query` |
| `interact` | `fn(url, goal, a)` | like `agent` |
| `price` | `fn(a)` | `{"results": [{"title","url","snippet","price"?,"currency"?,"extra"?}], "mode"}`; one result per plan, cheapest first; `mode` carries the API verdict (including `insufficient_data`, where priced plans are still returned with a note that one country or too few cannot be compared; empty only when nothing is priced); input `a.url`, optional `a.countries` (list of 2-letter codes), `a.fresh`; context.dev price.context.dev, key needed above 14 countries or with `fresh` |

For `search_*` ops the `ws` command layer uses `OPS["search_<type>"]` when `-t <type>` is images, podcasts or law; the old types still use `OPS["search"]` and branch on `a.type`.

### Optional fields on `a` (read with getattr; absent means "not requested")

- search: `as_of` (aware datetime: point-in-time search), `safesearch` ("off", "moderate", "strict"), `goggles` (list of goggle URLs or inline rules), `language` (ISO code), `max_age_hours` (int, freshness of the index copy), `no_cards` (bool), `session_id` (str), `lat`, `lon`, `city`, `repo`, `lang_filter`, `min_stars` (code search filters), `jurisdiction`, `court`, `schema` (JSON Schema for a structured synthesis), `papers_index` (bool), `dynamic` (bool; Exa legacy flag, now a no-op), `lane` (firecrawl; only `instant` is offered, any other value is ignored with a NOTE).
- fetch: `as_of`, `max_age_hours`, `include_selectors`, `exclude_selectors` (lists of CSS selectors), `country`, `ocr` (bool), `network` (bool: capture XHR calls), `proxy` (str), `partial` (bool: return what loaded on timeout), `links` (bool), `fmt` ("markdown", "html", "json"), `advanced` (bool: Parallel Extract `mode: "advanced"`; `cmd_fetch` restricts the order to parallel and errors when parallel is not requested; unavailable on `WS_EU=1`; `-q` becomes the objective), `zdr` and `redact_pii` (bool: only Firecrawl fetch honours them; `cmd_fetch` restricts the chain to adapters that honour every flag set, notes skipped providers, never falls back or uses a keyless adapter, and exits 1 if none is available or with `--advanced`).
- find price: `url`, `countries` (list of 2-letter codes), `fresh` (bool: bypass the cache, needs a key).
- research: `budget_usd` (float cap), `continue_id` (str: follow-up on an earlier run), `output_language`, `include`/`exclude` (domain lists), `output_length`, `effort`, `max_wait`.
- agent: `max_steps`, `max_duration`, `schema`, `stealth`, `proxy`, `max_wait`.
- global: `WS_EU=1` in `.env` selects the EU endpoint where a provider has one (Exa: search `auto`/`lite`, contents, decisions, agent; Parallel: search `turbo`/`fast`/`basic`, extract fast only); `WS_DRY_RUN=1` prints requests instead of sending them.

## Chains

`DEFAULT_CHAINS` (core) holds the orders. Override any order in `.env` with `WS_CHAIN_<OP>=a,b,c`. A chain lists only providers that have a `CAPS` entry for the op; others are reported as `unsupported` and skipped.

## Testing

- Offline: `python3 -m pytest tests -q` from `web-research/scripts` (on Windows without `python3`, use `python`; on Ubuntu/Debian install pytest with `sudo apt install python3-pytest` if missing). `wscore.testing.FakeHTTP` replaces `http_json`, so a test can assert the exact request body an adapter builds and feed it canned replies; an unmatched request fails the test. Name files `test_p_<provider>.py`.
- Request check without code: `WS_DRY_RUN=1 python3 web-research/scripts/ws.py search -p exa --only "x"` prints the request and exits.
- Static check: `python3 -m pyflakes <file>` (on Ubuntu/Debian install with `sudo apt install python3-pyflakes`, or `pip install pyflakes`). The star imports make it report "may be undefined, or defined from star imports" for every helper; those are expected when the name exists in `wscore.core`. Any other message is a bug.
- Live calls cost real money on the owner's accounts. Budget: at most a handful of calls per provider, each well under 5 cents, only to confirm a response shape that the docs leave unclear. Never run research, agent, monitor-creation, dataset or ultra/max-tier calls live. Delete anything a live test creates.
