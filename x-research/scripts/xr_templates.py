"""Prompt templates for Grok, and the parser and checks for what gets pasted back.

Every prompt has the same skeleton (ROLE, TASK, PARAMETERS, RULES, OUTPUT) and every
reply has the same envelope:

    XR-1A2B-1 BEGIN
    STATUS: ...
    SEARCHES: ...
    [POST] / [PROFILE] / [TREND] / [ARTICLE] / [ITEM] blocks
    NOTES: ...
    XR-1A2B-1 END items=N

The envelope is what lets the wizard tell a complete reply from a cut-off or wrong one.
Nothing here touches the network.
"""
import re
from datetime import datetime, timedelta, timezone

HANDLE_RE = re.compile(r"^[A-Za-z0-9_]{1,15}$")
STATUS_URL_RE = re.compile(
    r"https?://(?:www\.|mobile\.)?(?:x|twitter)\.com/([A-Za-z0-9_]{1,15}|i/web|i)/(?:status|article)/(\d{1,25})")
BLOCK_RE = re.compile(r"^[ \t>*#-]*\[(POST|PROFILE|TREND|ARTICLE|ITEM)\][ \t*]*$", re.M)
MARKER_RE = re.compile(r"\b(XR-[0-9A-F]{4}-\d+)[ \t]+(BEGIN|END)\b([^\n]*)")

# a quoted text: from <<< to the first >>> that ends a line, with no second <<< in between
QUOTED_RE = re.compile(r"<<<((?:(?!<<<).)*?)>>>[ \t]*$", re.S | re.M)

# ---------------------------------------------------------------- output blocks

POST_BLOCK = """[POST]
author: @handle
date: YYYY-MM-DD HH:MM UTC
url: https://x.com/handle/status/ID
reply_to: link of the post it answers, none if it is not a reply, or unknown
metrics: likes=N reposts=N replies=N views=N
complete: yes or no
text:
<<<
the exact text of the post
>>>"""

THREAD_BLOCK = POST_BLOCK.replace(
    "[POST]\n", "[POST]\nrole: parent, focal, author_followup, reply or quote\n")

PROFILE_BLOCK = """[PROFILE]
handle: @handle
name: display name
url: https://x.com/handle
joined: month and year
location: as written
website: link
followers: N
following: N
post_count: N
verified: yes, no or unknown
bio:
<<<
the exact bio
>>>"""

ARTICLE_BLOCK = """[ARTICLE]
author: @handle
date: YYYY-MM-DD HH:MM UTC
url: link to the article
title: the exact title
complete: yes or no
text:
<<<
the full article text, headings and paragraphs as written
>>>"""

TREND_BLOCK = """[TREND]
title: the trend as X shows it
category: as shown
post_count: N
url: link to the trend or to one post in it
description:
<<<
the description X itself shows, copied exactly, or unknown
>>>"""

ITEM_BLOCK = """[ITEM]
name: what this item is
value: the finding, copied from the source
url: link that shows it"""


# ---------------------------------------------------------------- spec fields

class SpecError(ValueError):
    pass


def _handles(v, field):
    if isinstance(v, str):
        v = [p for p in re.split(r"[,\s]+", v) if p]
    if not isinstance(v, list) or not v:
        raise SpecError(f"'{field}' must be a list of X handles")
    out = []
    for h in v:
        h = str(h).strip().lstrip("@")
        if not HANDLE_RE.match(h):
            raise SpecError(f"'{h}' is not a valid X handle")
        out.append(h)
    if len(out) > 10:
        raise SpecError(f"'{field}' takes at most 10 handles")
    return out


def _post_url(v):
    s = str(v).strip()
    if s.isdigit():
        return f"https://x.com/i/status/{s}"
    m = STATUS_URL_RE.search(s if "://" in s else "https://" + s)
    if not m:
        raise SpecError(f"'{s}' is not an X post or article link")
    return m.group(0)


def _owner(url):
    """'@handle' from a post link, or '' for the handle-less /i/ form."""
    handle = STATUS_URL_RE.search(url).group(1)
    return "" if handle in ("i", "i/web") else "@" + handle


def _text(v, field):
    s = str(v or "").strip()
    if not s:
        raise SpecError(f"'{field}' is empty")
    return s


def _day(v, field):
    try:
        return datetime.strptime(str(v), "%Y-%m-%d").date()
    except ValueError:
        raise SpecError(f"'{field}' must be YYYY-MM-DD") from None


def _int(v, field, lo, hi):
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        raise SpecError(f"'{field}' must be a whole number from {lo} to {hi}")
    return v


def utc_today():
    return datetime.now(timezone.utc).date()


def _window(spec, default_days=None):
    """(since, until) dates, either may be None."""
    since = _day(spec["since"], "since") if "since" in spec else None
    until = _day(spec["until"], "until") if "until" in spec else None
    days = spec.get("days", None if (since or until) else default_days)
    if days is not None and not since:
        since = (until or utc_today()) - timedelta(days=_int(days, "days", 1, 3650))
    if since and until and since > until:
        raise SpecError("'since' is after 'until'")
    return since, until


def _window_param(since, until):
    if since and until:
        return f"posted from {since} to {until} (UTC, inclusive)"
    if since:
        return f"posted on or after {since} (UTC)"
    if until:
        return f"posted on or before {until} (UTC)"
    return "any date"


# ---------------------------------------------------------------- templates
# Each returns: title, task, params (list of (name, value)), blocks (list), window.

def t_search(s):
    query = _text(s.get("query"), "query")
    since, until = _window(s)
    sort = s.get("sort", "top")
    if sort not in ("top", "latest"):
        raise SpecError("'sort' must be top or latest")
    params = [("query", query), ("dates", _window_param(since, until)),
              ("order", "newest first" if sort == "latest" else "X's top results first"),
              ("at most", f"{_int(s.get('limit', 20), 'limit', 1, 100)} posts")]
    if "from" in s:
        params.append(("only these authors", ", ".join("@" + h for h in _handles(s["from"], "from"))))
    if "exclude_from" in s:
        params.append(("skip these authors",
                       ", ".join("@" + h for h in _handles(s["exclude_from"], "exclude_from"))))
    if s.get("lang"):
        params.append(("language", str(s["lang"])))
    return (query, "Find posts on X that match the query below. Run more than one search if the "
            "first is thin (synonyms, both Top and Latest).", params, [POST_BLOCK], (since, until))


def t_account(s):
    handles = _handles(s.get("handles"), "handles")
    since, until = _window(s, default_days=7)
    names = ", ".join("@" + h for h in handles)
    params = [("accounts", names), ("dates", _window_param(since, until)),
              ("include their replies", "yes" if s.get("include_replies", True) else "no"),
              ("include their reposts", "yes" if s.get("include_reposts", False) else "no"),
              ("at most", f"{_int(s.get('limit', 20), 'limit', 1, 100)} posts per account")]
    return (names, "List what each of these accounts posted. Group by account, newest first. If an "
            "account posted nothing in the dates, say so in NOTES.", params, [POST_BLOCK], (since, until))


def t_thread(s):
    url = _post_url(s.get("url"))
    sort = s.get("sort", "top")
    if sort not in ("top", "latest"):
        raise SpecError("'sort' must be top or latest")
    params = [("post", url),
              ("replies to include", f"up to {_int(s.get('limit', 30), 'limit', 1, 100)}, "
                                     + ("newest first" if sort == "latest" else "most liked first"))]
    subject = f"{_owner(url)}'s post" if _owner(url) else f"post {url.rsplit('/', 1)[-1]}"
    return (subject, "Open this post and its conversation. Give, in this order: the posts it answers "
            "(oldest first), the post itself (role: focal), the author's own follow-ups, then replies "
            "and quote posts from other people. Say in NOTES if there are more replies than you could "
            "see.", params, [THREAD_BLOCK], (None, None))


def t_posts(s):
    raw = s.get("urls")
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list) or not raw:
        raise SpecError("'urls' must be a list of post links")
    if len(raw) > 25:
        raise SpecError("'urls' takes at most 25 links")
    urls = [_post_url(u) for u in raw]
    params = [(f"post {chr(97 + i)}", u) for i, u in enumerate(urls)]
    return (f"{len(urls)} linked post" + ("s" if len(urls) > 1 else ""),
            "Retrieve each linked post exactly. Give one block per link, in the order listed. If a "
            "post cannot be retrieved, still give its block with url filled in, text unknown and "
            "complete: no. Never fill it from memory.", params, [POST_BLOCK], (None, None))


def t_profile(s):
    handles = _handles(s.get("handles"), "handles")
    names = ", ".join("@" + h for h in handles)
    return (names, "Retrieve the profile of each account. After each profile, give its pinned post "
            "as a [POST] block if it has one.", [("accounts", names)],
            [PROFILE_BLOCK, POST_BLOCK], (None, None))


def t_article(s):
    url = _post_url(s.get("url"))
    return (_owner(url) or url, "Retrieve the full text of the X article (long-form post) at this link. If it does "
            "not fit in one reply, stop at a paragraph break and write complete: no.",
            [("article", url)], [ARTICLE_BLOCK], (None, None))


def t_trending(s):
    topic = str(s.get("topic") or "").strip()
    params = [("topic", topic or "anything"),
              ("at most", f"{_int(s.get('limit', 15), 'limit', 1, 50)} trends")]
    return (topic or "right now", "List what is trending on X right now"
            + (" within the topic below." if topic else "."), params, [TREND_BLOCK], (None, None))


def t_custom(s):
    task = _text(s.get("task"), "task")
    since, until = _window(s)
    params = [("dates", _window_param(since, until))]
    if "limit" in s:
        params.append(("at most", f"{_int(s['limit'], 'limit', 1, 100)} items"))
    title = task if len(task) <= 70 else task[:67].rstrip() + "..."
    return (title, task + "\nUse [POST] blocks for posts and [ITEM] blocks for anything else.",
            params, [POST_BLOCK, ITEM_BLOCK], (since, until))


_WINDOW = {"days", "since", "until"}
TEMPLATES = {
    #  name       (builder, label,          fields it accepts)
    "search": (t_search, "Search", {"query", "sort", "limit", "from", "exclude_from", "lang"} | _WINDOW),
    "account": (t_account, "Accounts", {"handles", "include_replies", "include_reposts", "limit"} | _WINDOW),
    "thread": (t_thread, "Thread", {"url", "limit", "sort"}),
    "posts": (t_posts, "Exact posts", {"urls"}),
    "profile": (t_profile, "Profiles", {"handles"}),
    "article": (t_article, "Article", {"url"}),
    "trending": (t_trending, "Trending", {"topic", "limit"}),
    "custom": (t_custom, "Question", {"task", "limit"} | _WINDOW),
}


HEADER = "X retrieval request"

ROLE = ("You are the retrieval step for another AI agent. Search X with your X search tool and hand "
        "back what it returns. The agent does all the reasoning, so do not summarise, interpret, rank "
        "by your own judgement, translate or comment.")

RULES = """1. Report only what your X search returned in this conversation. Never rebuild or guess a post, handle, date, number or link from memory.
2. Copy text exactly: line breaks, emoji, typos and the original language. If you only have part of a text, copy that part and write complete: no.
3. A field you were not shown is: unknown. Never estimate.
4. Write every link in full as plain text, like https://x.com/handle/status/ID with the real numeric ID. No citation cards, footnotes or markdown links.
5. Fewer real results are better than padded ones. If you cannot search X at all, write STATUS: no_x_search and stop."""

STATUS_LINE = "STATUS: ok, partial, none or no_x_search"
SEARCHES_LINE = "SEARCHES: the searches you ran, separated by ;"


def _is_echo(text):
    return HEADER in text and "You are the retrieval step" in text


def build_prompt(rid, task, parameters, blocks):
    shape = "\n\n".join(blocks)
    return f"""[{rid}] {HEADER}

ROLE
{ROLE}

TASK
{task}

PARAMETERS
{parameters}

RULES
{RULES}

OUTPUT
Reply with a single code block and nothing outside it, laid out exactly like this (repeat the block once per result):

{rid} BEGIN
{STATUS_LINE}
{SEARCHES_LINE}

{shape}

NOTES: limits you ran into, or none
{rid} END items=(number of blocks above)"""


def _block_name(block):
    return block.split("]", 1)[0] + "]"


def combined_prompt(requests):
    """One prompt that does every request, each answered in its own BEGIN..END envelope."""
    if len(requests) == 1:
        return requests[0]["prompt"]
    tag = requests[0]["rid"].rsplit("-", 1)[0]
    layouts, tasks, skeleton = [], [], []
    for r in requests:
        for block in r["blocks"]:
            if block not in layouts:
                layouts.append(block)
        use = " and ".join(_block_name(b) for b in r["blocks"])
        tasks.append(f"== {r['rid']} ==\n{r['task']}\n{r['parameters']}\nUse {use} blocks.")
        skeleton.append(f"{r['rid']} BEGIN\n{STATUS_LINE}\n{SEARCHES_LINE}\n\n(this task's blocks)\n\n"
                        f"NOTES: limits you ran into, or none\n{r['rid']} END items=(number of blocks in this task)")
    return f"""[{tag}] {HEADER}: {len(requests)} tasks

ROLE
{ROLE}

TASKS
Do every task. Search for each one separately and never mix their results.

""" + "\n\n".join(tasks) + f"""

RULES
{RULES}

BLOCK LAYOUTS (repeat a block once per result)

""" + "\n\n".join(layouts) + """

OUTPUT
Reply with a single code block and nothing outside it. Give the tasks in the order above, laid out exactly like this:

""" + "\n\n".join(skeleton)


def continue_prompt(rid):
    return f"""[{rid}] Continue

Your reply was cut off or incomplete. Continue the same request with the same rules and the same block layout, in a single code block. Do not repeat blocks you already sent. Start with {rid} BEGIN and finish with {rid} END items=(total blocks across all parts)."""


def continue_all_prompt(rids):
    return f"""[{rids[0].rsplit('-', 1)[0]}] Continue

Your reply was cut off or incomplete. Finish these tasks only: {", ".join(rids)}. Same rules and block layouts, in a single code block, each task from its own BEGIN line to its own END items= line. Do not repeat blocks you already sent."""


def more_prompt(rid):
    return f"""[{rid}] More results

Search again for the same request using different searches, and give only results you have not already sent. Same rules, same block layout, single code block, from {rid} BEGIN to {rid} END items=(total blocks across all parts). If there is nothing new, say so in NOTES. Do not pad."""


def _size(name, spec):
    """Rough number of result blocks, to judge whether one reply can hold every request."""
    if name == "account":
        return spec.get("limit", 20) * len(_handles(spec.get("handles"), "handles"))
    if name == "thread":
        return spec.get("limit", 30)
    if name == "posts":
        urls = spec.get("urls")
        return 1 if isinstance(urls, str) else len(urls)
    if name == "profile":
        return 2 * len(_handles(spec.get("handles"), "handles"))
    if name == "article":
        return 25
    return spec.get("limit", 15 if name == "trending" else 20)


def build_request(spec, rid):
    if not isinstance(spec, dict):
        raise SpecError("each request must be a JSON object")
    name = spec.get("template")
    if name not in TEMPLATES:
        raise SpecError(f"'template' must be one of: {', '.join(TEMPLATES)}")
    builder, label, fields = TEMPLATES[name]
    unknown = set(spec) - fields - {"template", "extra", "title"}
    if unknown:
        raise SpecError(f"{name}: unknown field(s) {', '.join(sorted(unknown))}; "
                        f"it accepts {', '.join(sorted(fields | {'extra', 'title'}))}")
    subject, task, params, blocks, (since, until) = builder(spec)
    extra = str(spec.get("extra") or "").strip()
    if extra:
        task = f"{task}\nAlso: {extra}"
    parameters = "\n".join(f"- {k}: {v}" for k, v in params + [("today", utc_today())])
    return {
        "rid": rid, "template": name, "label": label,
        "title": str(spec.get("title") or subject),
        "since": str(since) if since else None, "until": str(until) if until else None,
        "task": task, "parameters": parameters, "blocks": blocks, "size": _size(name, spec),
        "prompt": build_prompt(rid, task, parameters, blocks),
        "continue_prompt": continue_prompt(rid), "more_prompt": more_prompt(rid),
    }


# ---------------------------------------------------------------- routing pasted text

def split_reply(text, rids):
    """({rid: its part of the text}, foreign ids, is_prompt). Nothing is dropped or rewritten."""
    if _is_echo(text):
        return {}, [], True
    marks = [(m.start(), m.group(1)) for m in MARKER_RE.finditer(_mask(text))]
    own = list(dict.fromkeys(rid for _, rid in marks if rid in rids))
    foreign = sorted({rid for _, rid in marks if rid not in rids})
    if len(own) <= 1:
        return ({own[0]: text} if own else {}), foreign, False
    cuts = []  # (offset of the line where the text turns to another request, rid)
    for pos, rid in marks:
        if rid in rids and (not cuts or cuts[-1][1] != rid):
            cuts.append((text.rfind("\n", 0, pos) + 1, rid))
    cuts[0] = (0, cuts[0][1])
    parts = {}
    for i, (start, rid) in enumerate(cuts):
        end = cuts[i + 1][0] if i + 1 < len(cuts) else len(text)
        parts[rid] = parts.get(rid, "") + text[start:end]
    return {rid: part.strip("\n") for rid, part in parts.items()}, foreign, False


def merge(request, old, new):
    """(text to keep, what happened) when more text arrives for a request."""
    old, new = old.replace("\r\n", "\n"), new.replace("\r\n", "\n")
    if not old.strip():
        return new, "added"
    if new.strip() in old:
        return old, "already there"
    before = check(request, old)
    if before["level"] == "bad" or before["status"] in ("no_x_search", "none") or old.strip() in new:
        return new, "replaced"
    return old.rstrip() + "\n\n" + new.lstrip(), "appended"


# ---------------------------------------------------------------- reading replies

def post_time(post_id):
    """UTC time encoded in an X post id, or None for ids from before late 2010."""
    n = int(post_id)
    if n < 30_000_000_000:
        return None
    try:
        return datetime.fromtimestamp(((n >> 22) + 1288834974657) / 1000, timezone.utc)
    except (OverflowError, OSError, ValueError):
        return datetime.max.replace(tzinfo=timezone.utc)


def _mask(text):
    """Blank out quoted post text, keeping offsets, so its words are never read as layout."""
    return QUOTED_RE.sub(lambda q: re.sub(r"[^\n]", " ", q.group(0)), text)


def _fields(body):
    """Key/value lines and the <<< >>> text of one block."""
    out = {}
    quoted = QUOTED_RE.search(body)
    if quoted:
        out["_text"] = quoted.group(1).strip()
        body = body[:quoted.start()] + body[quoted.end():]
    elif "<<<" in body:  # the reply stopped inside the text
        body, _, rest = body.partition("<<<")
        out["_text"] = rest.strip()
        out["_cut"] = True
    for line in body.splitlines():
        m = re.match(r"^[ \t>*-]*\**([a-z_]+)\**[ \t]*:[ \t]*(.*)$", line, re.I)
        if m:
            out.setdefault(m.group(1).lower(), m.group(2).strip().strip("*"))
    return out


def parse_items(text):
    masked = _mask(text)
    marks = list(BLOCK_RE.finditer(masked))
    items = []
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        # a block never runs past the envelope's closing lines
        cut = re.search(r"^[ \t]*(?:NOTES:|XR-[0-9A-F]{4}-\d+[ \t]+(?:BEGIN|END))",
                        masked[m.end():end], re.M)
        if cut:
            end = m.end() + cut.start()
        items.append((m.group(1), _fields(text[m.end():end])))
    # a block the reply broke off in, sent again in the continuation, counts once
    whole = {f.get("url") for _, f in items if not f.get("_cut")}
    return [(k, f) for k, f in items if not (f.get("_cut") and f.get("url") in whole)]


def _item_view(kind, f, request, seen, now):
    url = f.get("url", "")
    m = STATUS_URL_RE.search(url)
    flags = []
    author = f.get("author") or f.get("handle") or ""
    if m:
        handle, pid = m.group(1), m.group(2)
        when = post_time(pid)
        if when is None:
            flags.append("link id is too small to be a recent post")
        elif when > now + timedelta(days=1):
            flags.append("link id points to the future")
        else:
            claimed = re.search(r"\d{4}-\d{2}-\d{2}", f.get("date", ""))
            if claimed:
                try:
                    gap = abs((datetime.strptime(claimed.group(0), "%Y-%m-%d").date() - when.date()).days)
                    if gap > 1:
                        flags.append(f"date says {claimed.group(0)}, link id says {when.date()}")
                except ValueError:
                    flags.append("date is not a real date")
            # thread parents and pinned posts may legitimately be older than any window
            since, until = request.get("since"), request.get("until")
            if kind == "POST" and ((since and str(when.date()) < since) or
                                   (until and str(when.date()) > until)):
                flags.append(f"outside the requested dates ({when.date()})")
        if pid.endswith("000000"):
            flags.append("link id is suspiciously round")
        a = author.lstrip("@").split()[0] if author.strip("@ ") else ""
        if (a and HANDLE_RE.match(a) and a.lower() not in ("unknown", handle.lower())
                and handle not in ("i", "i/web")):
            flags.append(f"link is @{handle}, author says @{a}")
        if pid in seen:
            flags.append("same post listed twice")
        seen.add(pid)
    elif kind in ("POST", "ARTICLE"):
        flags.append("no usable link")
    if f.get("_cut"):
        flags.append("text breaks off")
    elif f.get("complete", "").lower().startswith("no"):
        flags.append("Grok marked the text incomplete")
    head = f.get("_text") or f.get("title") or f.get("value") or f.get("name") or ""
    return {"kind": kind, "who": author or f.get("title") or f.get("name") or kind.title(),
            "date": f.get("date") or f.get("joined") or "", "url": m.group(0) if m else url,
            "preview": " ".join(head.split())[:160], "flags": flags}


def check(request, text, now=None):
    """What the pasted reply looks like. Warns; never edits or rejects the text."""
    now = now or datetime.now(timezone.utc)
    text = text.replace("\r\n", "\n")
    rid = request["rid"]
    res = {"level": "empty", "messages": [], "items": [], "complete": False, "status": None}
    if not text.strip():
        return res

    def say(level, msg):
        res["messages"].append({"level": level, "text": msg})

    if _is_echo(text):
        say("bad", "This is the prompt itself, not Grok's reply. Copy what Grok answered and paste it here.")
        res["level"] = "bad"
        return res

    layout = _mask(text)
    marks = MARKER_RE.findall(layout)
    own = [m for m in marks if m[0] == rid]
    others = sorted({m[0] for m in marks if m[0] != rid})
    if others:
        say("bad", f"This looks like the reply to a different request ({', '.join(others)}).")

    seen = set()
    res["items"] = [_item_view(k, f, request, seen, now) for k, f in parse_items(text)]
    n = len(res["items"])

    statuses = re.findall(r"^[ \t*]*STATUS\**:[ \t]*([A-Za-z_]+)", layout, re.M)
    res["status"] = statuses[-1].lower() if statuses else None
    if res["status"] == "no_x_search":
        say("bad", "Grok says it could not search X. Try the other Grok, grok.com or Grok inside X.")
    elif res["status"] == "none":
        say("warn", "Grok found nothing for this request.")
    elif res["status"] == "partial":
        say("warn", "Grok says the result is partial.")

    ends = [m for m in own if m[1] == "END"]
    last_marker = own[-1][1] if own else None
    if last_marker == "END":
        res["complete"] = True
        counts = [int(c.group(1)) for m in ends if (c := re.search(r"items\s*=\s*\(?(\d+)", m[2]))]
        if counts and counts[-1] != n and sum(counts) != n:
            say("warn", f"The end line says {counts[-1]} items but {n} are here. Part may be missing.")
            res["complete"] = False
    elif res["status"] != "no_x_search":
        if own or n:
            say("warn", "Looks cut off: the end line is missing. Use the continue prompt, then paste "
                        "the rest below this.")
        else:
            say("warn", "This doesn't follow the requested layout. You can still send it as it is.")

    flagged = sum(1 for it in res["items"] if it["flags"])
    if flagged:
        say("warn", f"{flagged} of {n} items {'has' if flagged == 1 else 'have'} something that "
                    "doesn't add up (marked below).")
    if not n and not own:
        links = len({m.group(2) for m in STATUS_URL_RE.finditer(text)})
        if links:
            say("info", f"{links} X post link{'' if links == 1 else 's'} found in the text.")

    levels = {m["level"] for m in res["messages"]}
    res["level"] = "bad" if "bad" in levels else "warn" if "warn" in levels else "ok"
    if res["level"] == "ok" and res["complete"]:
        say("ok", f"Complete reply, {n} item" + ("" if n == 1 else "s") + ".")
    return res
