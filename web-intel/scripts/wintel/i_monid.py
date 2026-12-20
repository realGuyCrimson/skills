"""wintel.i_monid: Monid Simple Free Tools (`sft`) adapters for the professional `wi` commands.

CAPS maps a pro op name to its adapter; wintel/registry.py builds the tables. See reference/ARCHITECTURE.md.

Two ops, both free (no credits, daily caps per workspace):
  people  action "search": /free/linkedin/search mapped from query/filters (title, company, location), max 10.
          When that finds nothing and the request is free text (no title/company/location filters), falls back to
          /free/people/search-by-description (plain-language search, up to 10 people, about a minute, no emails).
          action "enrich": /free/linkedin/enrich + /free/people/enrich (work email) by LinkedIn URL, or by a
          confident LinkedIn search hit for --name + --company. Monid has no reverse-email lookup.
  social  platform + action mapped through SOCIAL_MAP to one of the 25 free social endpoints; a.target goes in
          the endpoint's primary field, --param k=v fills extra schema fields (coerced per the endpoint schema),
          and a.num sets the limit field and caps the returned list.

All HTTP lives in wscore.p_monid (`run_sft`); this module only builds bodies, calls it and normalizes outputs.
"""
from __future__ import annotations

import unicodedata

from wscore.core import *  # noqa: F401,F403


SOCIAL_MODE_LIMIT_NOTE = "monid sft social tools share a free limit of 50/hour and 200/day"
# search-by-description takes about a minute (inspect p50 64s, p95 70s); allow well beyond run_sft's 90s default.
DESCRIPTION_TIMEOUT = 180
DESCRIPTION_FALLBACK_NOTE = (
    "monid sft linkedin search found nothing; fell back to /free/people/search-by-description "
    "(plain-language search, up to 10 people, about a minute, no emails; 3/min and 30/day)"
)


def _sft(endpoint: str, body: dict, *, timeout: float | None = None):
    """Call p_monid.run_sft through the module so tests can monkeypatch `p_monid.run_sft`."""
    from wscore import p_monid
    if timeout is None:
        return p_monid.run_sft(endpoint, body)
    return p_monid.run_sft(endpoint, body, timeout=timeout)


def _dict_arg(v, name="filters"):
    """`filters`/`params` may arrive as a dict or as a JSON string (tests, another command layer)."""
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except json.JSONDecodeError:
            raise ProviderError("unsupported", f"monid {name} must be a JSON object")
    if v and not isinstance(v, dict):
        raise ProviderError("unsupported", f"monid {name} must be a JSON object")
    return v or {}


def _present(v) -> bool:
    return v not in (None, "") and not (isinstance(v, str) and not v.strip())


# ---------------------------------------------------------------- people

def _person_record(p: dict, linkedin_fallback=None) -> dict:
    p = p or {}
    li = p.get("linkedinUrl") or p.get("linkedin_url") or p.get("linkedin") or linkedin_fallback
    email = p.get("email")
    emails = list(p.get("emails") or ([email] if email else []))
    rec = {
        "name": p.get("name"),
        "title": p.get("title"),
        "company": p.get("company"),
        "domain": p.get("domain"),
        "location": p.get("location"),
        "linkedin": li,
        "email": email,
        "emails": emails,
        "phones": list(p.get("phones") or []),
        "sources": [li] if li else [],
    }
    for key in ("headline", "bio", "experience", "education", "skills"):
        if key in p and p.get(key) is not None:
            rec[key] = p[key]
    return rec


def _people_items(r) -> list:
    if isinstance(r, list):
        return r
    if isinstance(r, dict):
        if isinstance(r.get("people"), list):
            return r["people"]
        lists = [v for v in r.values() if isinstance(v, list)]
        if len(lists) == 1:
            return lists[0]
        return [r] if r else []
    return []


def _num(a) -> int:
    num = getattr(a, "num", None)
    if num in (None, ""):
        return 10
    if isinstance(num, bool):
        raise ProviderError("unsupported", f"monid people search num must be a whole number, got {num!r}")
    try:
        if isinstance(num, float) and not num.is_integer():
            raise ValueError
        n = int(num)
    except (TypeError, ValueError):
        raise ProviderError("unsupported", f"monid people search num must be a whole number, got {num!r}")
    if n < 0:
        raise ProviderError("unsupported", f"monid people search num must be a non-negative whole number, got {num!r}")
    return n


def _people_search(a):
    query = getattr(a, "query", None)
    filters = _dict_arg(getattr(a, "filters", None), "filters")
    title = filters.get("title")
    company = filters.get("company")
    location = filters.get("location")
    if not any(_present(v) for v in (query, title, company, location)):
        raise ProviderError("unsupported",
                            "monid people search needs a query or one of the filters: title, company, location")
    asked = _num(a)
    if asked == 0:
        return {"records": [], "mode": "monid sft linkedin search (free)"}
    if asked > 10:
        NOTES.append(f"monid sft linkedin/search is capped at 10 results by the free endpoint (asked for {asked})")
    limit = max(1, min(asked, 10))
    body = {}
    if _present(query):
        body["keywords"] = str(query)
    if _present(title):
        body["title"] = str(title)
    if _present(company):
        body["company"] = str(company)
    if _present(location):
        body["location"] = str(location)
    body["limit"] = limit
    try:
        items = _people_items(_sft("/free/linkedin/search", body))
    except ProviderError as e:
        if e.kind != "empty":
            raise
        items = []
    if items:
        records = [_person_record(p) for p in items[:limit]]
        return {"records": records, "mode": "monid sft linkedin search (free)"}
    if _present(query) and not any(_present(v) for v in (title, company, location)):
        desc = str(query).strip()
        if len(desc) >= 3 and len(desc.split()) >= 3:
            NOTES.append(DESCRIPTION_FALLBACK_NOTE)
            if len(desc) > 500:
                desc = desc[:500]
                NOTES.append("monid sft search-by-description: description truncated to 500 characters")
            try:
                r = _sft("/free/people/search-by-description",
                         {"description": desc, "limit": limit}, timeout=DESCRIPTION_TIMEOUT)
            except ProviderError as e:
                if e.kind == "empty":
                    raise ProviderError("empty", "no people matched") from None
                raise
            desc_items = _people_items(r)
            if not desc_items:
                raise ProviderError("empty", "no people matched")
            records = [_person_record(p) for p in desc_items[:limit]]
            return {"records": records, "mode": "monid sft people search-by-description (free)"}
    raise ProviderError("empty", "no people matched")


def _fold_name(value) -> str:
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return text.casefold()


def _name_tokens_match(want, got) -> bool:
    tokens = re.findall(r"[^\W_]+", _fold_name(want))
    words = set(re.findall(r"[^\W_]+", _fold_name(got)))
    return bool(tokens) and all(t in words for t in tokens)


def _redact_note(text) -> str:
    from wscore import p_monid
    return p_monid._redact(text)


def _profile_record(r, linkedin):
    if isinstance(r, list):
        r = r[0] if r else {}
    if not isinstance(r, dict):
        r = {}
    if not any(r.get(k) for k in ("name", "linkedinUrl", "headline", "title", "company", "location")):
        return None
    rec = _person_record(r, linkedin_fallback=linkedin)
    if linkedin and not rec.get("linkedin"):
        rec["linkedin"] = linkedin
    if rec.get("linkedin") and rec["linkedin"] not in rec["sources"]:
        rec["sources"].insert(0, rec["linkedin"])
    return rec


def _email_info(r):
    if isinstance(r, list):
        r = r[0] if r else {}
    if not isinstance(r, dict):
        return None
    email = r.get("email") or r.get("workEmail") or r.get("work_email")
    employer = r.get("employer") if isinstance(r.get("employer"), dict) else {}
    domain = r.get("domain") or employer.get("domain")
    company = employer.get("name") or r.get("company")
    if not (email or domain or company):
        return None
    return {"email": email, "domain": domain, "company": company}


def _people_enrich(a):
    linkedin = getattr(a, "linkedin_url", None) or getattr(a, "linkedin", None)
    name = getattr(a, "name", None)
    company = getattr(a, "company", None)
    email_arg = getattr(a, "email", None)

    if not linkedin:
        if _present(name) and _present(company):
            try:
                r = _sft("/free/linkedin/search", {"keywords": str(name), "company": str(company)})
            except ProviderError as e:
                if e.kind == "empty":
                    raise ProviderError("empty", "no confident match") from None
                raise
            hits = _people_items(r)
            linkedin = None
            for hit in hits:
                if not isinstance(hit, dict):
                    continue
                hit_name = hit.get("name")
                if not _present(hit_name):
                    continue
                li = hit.get("linkedinUrl") or hit.get("linkedin_url") or hit.get("linkedin")
                if not _present(li):
                    continue
                if _name_tokens_match(name, hit_name):
                    linkedin = li
                    break
            if not linkedin:
                raise ProviderError("empty", "no confident match")
            NOTES.append("monid sft people enrich: matched the LinkedIn profile by name (a.name + a.company), "
                         "not a LinkedIn URL")
        elif _present(email_arg):
            raise ProviderError("unsupported",
                                "monid has no reverse-email lookup: pass --linkedin-url, or --name with --company")
        else:
            raise ProviderError("unsupported",
                                "monid people enrich needs a LinkedIn URL, or a name and company")
    linkedin = str(linkedin)

    profile = None
    try:
        profile = _profile_record(_sft("/free/linkedin/enrich", {"url": linkedin}), linkedin)
    except ProviderError as e:
        if e.kind != "empty":
            raise

    email_info = None
    email_skipped = False
    try:
        email_info = _email_info(_sft("/free/people/enrich", {"url": linkedin}))
    except ProviderError as e:
        if profile is None:
            if e.kind == "empty":
                raise ProviderError("empty", "no LinkedIn profile or work email found") from None
            raise
        email_skipped = True
        NOTES.append(f"monid sft people enrich: work email lookup skipped ({e.kind}): "
                     f"{_redact_note(e.msg)}")

    if profile is None and email_info is None:
        raise ProviderError("empty", "no LinkedIn profile or work email found")

    if profile is not None:
        rec = profile
    else:
        rec = _person_record({}, linkedin_fallback=linkedin)
    if profile is not None and email_info is None and not email_skipped:
        NOTES.append("monid sft people enrich: no work email found for this LinkedIn profile")

    if email_info:
        em = email_info.get("email")
        if em:
            rec["email"] = em
            emails = list(rec.get("emails") or [])
            if em not in emails:
                emails.insert(0, em)
            rec["emails"] = emails
        if email_info.get("domain") and not rec.get("domain"):
            rec["domain"] = email_info["domain"]
        if email_info.get("company") and not rec.get("company"):
            rec["company"] = email_info["company"]
    return {"records": [rec], "mode": "monid sft linkedin enrich + work email (free)"}


def monid_people(a):
    action = str(getattr(a, "action", None) or "search").lower()
    if action == "search":
        return _people_search(a)
    if action == "enrich":
        return _people_enrich(a)
    raise ProviderError("unsupported", f"people action {action!r} is not supported by monid")


# ---------------------------------------------------------------- social

# (platform, action) -> (endpoint, target_field, limit_field_or_None). Learned from the free /v1/inspect schemas.
SOCIAL_MAP = {
    ("youtube", "search"): ("/free/youtube/search", "query", "limit"),
    ("youtube", "video"): ("/free/youtube/video", "video", None),
    ("youtube", "channel"): ("/free/youtube/channel-videos", "channel", "limit"),
    ("youtube", "profile"): ("/free/youtube/channel", "channel", None),
    ("youtube", "comments"): ("/free/youtube/comments", "video", "limit"),
    ("youtube", "transcript"): ("/free/youtube/transcript", "video", None),
    ("reddit", "search"): ("/free/reddit/search", "query", "limit"),
    ("reddit", "subreddit"): ("/free/reddit/subreddit-posts", "subreddit", "limit"),
    ("reddit", "post"): ("/free/reddit/post", "post", None),
    ("reddit", "comments"): ("/free/reddit/comments", "post", "limit"),
    ("reddit", "user"): ("/free/reddit/user", "handle", None),
    ("tiktok", "search"): ("/free/tiktok/search", "query", "limit"),
    ("tiktok", "profile"): ("/free/tiktok/profile", "handle", None),
    ("tiktok", "video"): ("/free/tiktok/video", "video", None),
    ("tiktok", "videos"): ("/free/tiktok/videos", "handle", "limit"),
    ("tiktok", "comments"): ("/free/tiktok/comments", "video", "limit"),
    ("tiktok", "transcript"): ("/free/tiktok/transcript", "video", None),
    ("x", "search"): ("/free/x/search", "query", "limit"),
    ("x", "profile"): ("/free/x/profile", "handle", None),
    ("x", "replies"): ("/free/x/replies", "post", "limit"),
    ("x", "followers"): ("/free/x/followers", "handle", "limit"),
    ("instagram", "profile"): ("/free/instagram/profile", "handle", None),
    ("instagram", "posts"): ("/free/instagram/posts", "handle", "limit"),
    ("instagram", "reels"): ("/free/instagram/reels", "handle", "limit"),
    ("instagram", "comments"): ("/free/instagram/comments", "post", "limit"),
}

SOCIAL_ACTIONS = {}
for _key in SOCIAL_MAP:
    SOCIAL_ACTIONS.setdefault(_key[0], []).append(_key[1])

# Field types/ranges/required descriptions from /v1/inspect, used for target errors and --param coercion.
_ENDPOINT_FIELDS = {
    "/free/youtube/search": {
        "query": {"type": "string", "required": True,
                  "description": "What to search YouTube for. Example: 'deno 2 release'."},
        "limit": {"type": "integer", "default": 10, "minimum": 1, "maximum": 10},
    },
    "/free/youtube/video": {
        "video": {"type": "string", "required": True,
                  "description": "The video: a watch, youtu.be or shorts URL, or the 11-character id. "
                                 "Example: https://youtu.be/jNQXAC9IVRw."},
    },
    "/free/youtube/channel": {
        "channel": {"type": "string", "required": True,
                    "description": "The channel: a handle (@mkbhd), a channel URL or a channel id (UC...). "
                                   "Example: @mkbhd."},
    },
    "/free/reddit/search": {
        "query": {"type": "string", "required": True,
                  "description": "What to search Reddit posts for. Example: 'deno vs bun'."},
        "sort": {"type": "string", "default": "relevance",
                 "enum": ["relevance", "new", "top", "comments"],
                 "description": "relevance (default), new, top (highest score) or comments (most commented)."},
        "postedWithin": {"type": "string", "default": "this-month",
                         "enum": ["yesterday", "this-week", "this-month", "this-year", "all-time"]},
        "limit": {"type": "integer", "default": 10, "minimum": 1, "maximum": 25},
    },
    "/free/tiktok/comments": {
        "video": {"type": "string", "required": True,
                  "description": "The video: its URL or numeric id. "
                                 "Example: https://www.tiktok.com/@nasa/video/7665075736742530317."},
        "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 20},
    },
    "/free/instagram/profile": {
        "handle": {"type": "string", "required": True,
                   "description": "The account: a username, @username or profile URL. Example: natgeo."},
    },
    "/free/instagram/comments": {
        "post": {"type": "string", "required": True,
                 "description": "The post or reel: its URL or shortcode. "
                                "Example: https://www.instagram.com/p/DAjfqrnOZ7a/."},
        "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 50},
    },
    "/free/youtube/channel-videos": {
        "channel": {"type": "string", "required": True,
                    "description": "The channel: a handle (@mkbhd), a channel URL or a channel id (UC...). "
                                   "Example: @mkbhd."},
        "limit": {"type": "integer", "default": 10, "minimum": 1, "maximum": 10},
    },
    "/free/youtube/comments": {
        "video": {"type": "string", "required": True,
                  "description": "The video: a watch, youtu.be or shorts URL, or the 11-character id. "
                                 "Example: https://youtu.be/jNQXAC9IVRw."},
        "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 20},
    },
    "/free/youtube/transcript": {
        "video": {"type": "string", "required": True,
                  "description": "The video: a watch, youtu.be or shorts URL, or the 11-character id. "
                                 "Example: https://youtu.be/jNQXAC9IVRw."},
        "language": {"type": "string"},
    },
    "/free/reddit/subreddit-posts": {
        "subreddit": {"type": "string", "required": True,
                      "description": "The subreddit: its name, r/name or URL. Example: programming."},
        "sort": {"type": "string", "default": "hot", "enum": ["hot", "new", "top"]},
        "limit": {"type": "integer", "default": 10, "minimum": 1, "maximum": 25},
        "postedWithin": {"type": "string",
                         "enum": ["yesterday", "this-week", "this-month", "this-year", "all-time"]},
    },
    "/free/reddit/post": {
        "post": {"type": "string", "required": True,
                 "description": "The post: its URL or id. Example: https://www.reddit.com/r/Deno/comments/1xvtz0z/."},
    },
    "/free/reddit/comments": {
        "post": {"type": "string", "required": True,
                 "description": "The post: its URL or id. Example: https://www.reddit.com/r/Deno/comments/1xvtz0z/."},
        "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 25},
    },
    "/free/reddit/user": {
        "handle": {"type": "string", "required": True,
                   "description": "The account: a username, u/username or profile URL. Example: spez."},
    },
    "/free/tiktok/search": {
        "query": {"type": "string", "required": True,
                  "description": "What to search TikTok videos for. Example: 'space telescope'."},
        "limit": {"type": "integer", "default": 10, "minimum": 1, "maximum": 20},
        "postedWithin": {"type": "string",
                         "enum": ["yesterday", "this-week", "this-month", "last-3-months", "last-6-months"]},
        "sortBy": {"type": "string", "enum": ["relevance", "most-liked", "date-posted"]},
    },
    "/free/tiktok/profile": {
        "handle": {"type": "string", "required": True,
                   "description": "The account: a username, @username or profile URL. Example: nasa."},
    },
    "/free/tiktok/video": {
        "video": {"type": "string", "required": True,
                  "description": "The video: its URL or numeric id. "
                                 "Example: https://www.tiktok.com/@nasa/video/7665075736742530317."},
    },
    "/free/tiktok/videos": {
        "handle": {"type": "string", "required": True,
                   "description": "The account: a username, @username or profile URL. Example: nasa."},
        "limit": {"type": "integer", "default": 10, "minimum": 1, "maximum": 10},
    },
    "/free/tiktok/transcript": {
        "video": {"type": "string", "required": True,
                  "description": "The video: its URL or numeric id. "
                                 "Example: https://www.tiktok.com/@nasa/video/7665075736742530317."},
    },
    "/free/x/search": {
        "query": {"type": "string", "required": True,
                  "description": "Keywords to find in X posts, sent to Google Search, not X's own search. "
                                 "Narrow by date with after:YYYY-MM-DD and before:YYYY-MM-DD; X's since: and "
                                 "until: usually make it answer 404, lang: is ignored and from:handle is read "
                                 "as a plain keyword. Example: 'artemis launch'."},
        "limit": {"type": "integer", "default": 10, "minimum": 1, "maximum": 10},
    },
    "/free/x/profile": {
        "handle": {"type": "string", "required": True,
                   "description": "The account: a username, @username or profile URL. Example: nasa."},
    },
    "/free/x/replies": {
        "post": {"type": "string", "required": True,
                 "description": "The post: its URL or numeric id. "
                                "Example: https://x.com/NASA/status/1863613367423541248."},
        "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 50},
    },
    "/free/x/followers": {
        "handle": {"type": "string", "required": True,
                   "description": "The account: a username, @username or profile URL. Example: nasa."},
        "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 50},
    },
    "/free/instagram/posts": {
        "handle": {"type": "string", "required": True,
                   "description": "The account: a username, @username or profile URL. Example: natgeo."},
        "limit": {"type": "integer", "default": 12, "minimum": 1, "maximum": 36},
    },
    "/free/instagram/reels": {
        "handle": {"type": "string", "required": True,
                   "description": "The account: a username, @username or profile URL. Example: natgeo."},
        "limit": {"type": "integer", "default": 12, "minimum": 1, "maximum": 12},
        "cursor": {"type": "string"},
    },
}


def _coerce_param(value, spec):
    """Coerce digit strings / true-false only when the endpoint schema says integer / boolean."""
    if not isinstance(value, str) or not spec:
        return value
    typ = spec.get("type")
    if typ == "integer" and re.fullmatch(r"[+-]?\d+", value):
        return int(value)
    if typ == "boolean" and value.strip().lower() in ("true", "false"):
        return value.strip().lower() == "true"
    return value


_SINGLE_OBJECT_ENDPOINTS = {
    "/free/youtube/video", "/free/youtube/channel", "/free/youtube/transcript",
    "/free/reddit/post", "/free/reddit/user",
    "/free/tiktok/profile", "/free/tiktok/video", "/free/tiktok/transcript",
    "/free/x/profile", "/free/instagram/profile",
}


def _normalize_social(r, single: bool = False) -> list:
    if isinstance(r, list):
        items = r
    elif isinstance(r, dict):
        if single:
            items = [r]
        else:
            lists = [v for v in r.values() if isinstance(v, list)]
            items = lists[0] if len(lists) == 1 else [r]
    elif r is None:
        items = []
    else:
        items = [r]
    return items


def monid_social(a):
    platform = str(getattr(a, "platform", None) or "").strip().lower()
    action = str(getattr(a, "action", None) or "").strip().lower()
    if platform not in SOCIAL_ACTIONS:
        raise ProviderError("unsupported",
                            f"unknown social platform {platform!r}: use one of {', '.join(SOCIAL_ACTIONS)}")
    if action not in SOCIAL_ACTIONS[platform]:
        raise ProviderError("unsupported",
                            f"unknown {platform} action {action!r}: valid actions: "
                            f"{', '.join(SOCIAL_ACTIONS[platform])}")
    endpoint, target_field, limit_field = SOCIAL_MAP[(platform, action)]
    fields = _ENDPOINT_FIELDS.get(endpoint, {})
    target = getattr(a, "target", None)
    if target is None or not str(target).strip():
        desc = (fields.get(target_field) or {}).get("description") or f"{target_field} is required"
        raise ProviderError("unsupported",
                            f"monid sft {platform} {action} needs a target ({target_field}): {desc}")
    body = {}
    params = _dict_arg(getattr(a, "params", None), "params")
    for key, val in params.items():
        if val is None:
            continue
        key = str(key)
        body[key] = _coerce_param(val, fields.get(key))
    body[target_field] = str(target)

    num = getattr(a, "num", None)
    if limit_field and num not in (None, ""):
        try:
            n = int(num)
        except (TypeError, ValueError):
            raise ProviderError("unsupported", f"monid social num must be a whole number, got {num!r}")
        n = max(1, n)
        maximum = (fields.get(limit_field) or {}).get("maximum")
        if maximum is not None and n > maximum:
            NOTES.append(f"monid sft {platform} {action} returns at most {maximum} results per call; "
                         f"asked for {n}")
            n = maximum
        body[limit_field] = n
    elif limit_field and isinstance(body.get(limit_field), int):
        maximum = (fields.get(limit_field) or {}).get("maximum")
        if maximum is not None and body[limit_field] > maximum:
            NOTES.append(f"monid sft {platform} {action} returns at most {maximum} results per call; "
                         f"asked for {body[limit_field]}")
            body[limit_field] = maximum

    try:
        r = _sft(endpoint, body)
    except ProviderError as e:
        if e.kind in ("exhausted", "rate") and SOCIAL_MODE_LIMIT_NOTE not in NOTES:
            NOTES.append(SOCIAL_MODE_LIMIT_NOTE)
        raise
    results = _normalize_social(r, single=endpoint in _SINGLE_OBJECT_ENDPOINTS)
    if num not in (None, ""):
        try:
            results = results[: max(0, int(num))]
        except (TypeError, ValueError):
            pass
    return {"results": results, "mode": f"monid sft {platform} {action} (free)"}


CAPS = {
    "people": monid_people,
    "social": monid_social,
}

JOBS = {}
