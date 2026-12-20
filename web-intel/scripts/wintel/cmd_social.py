"""wintel.cmd_social: `wi social` (free social-media reads through Monid's sft tier)."""
from __future__ import annotations

import argparse

from wscore.core import *  # noqa: F401,F403

from .common import deliver, run_op
from .output import info

# Hardcoded on purpose: the command layer validates the platform/action pair without importing i_monid.
SOCIAL_ACTIONS = {
    "youtube": ("search", "video", "channel", "profile", "comments", "transcript"),
    "reddit": ("search", "subreddit", "post", "comments", "user"),
    "tiktok": ("search", "profile", "video", "videos", "comments", "transcript"),
    "x": ("search", "profile", "replies", "followers"),
    "instagram": ("profile", "posts", "reels", "comments"),
}
_ALL_ACTIONS = tuple(dict.fromkeys(act for actions in SOCIAL_ACTIONS.values() for act in actions))


def _param_arg(text: str) -> str:
    key, sep, _ = str(text).partition("=")
    if not sep or not key.strip():
        raise argparse.ArgumentTypeError(f"--param {text!r}: expected key=value (e.g. --param limit=25)")
    return str(text)


class _PairAction(argparse.Action):
    """Reject an action that does not belong to the platform given just before it."""

    def __call__(self, parser, namespace, values, option_string=None):
        if values is None:  # nargs="?" still calls the action with the default when the positional is omitted
            setattr(namespace, self.dest, None)
            return
        platform = getattr(namespace, "platform", None)
        if platform is None:
            parser.error("social needs PLATFORM before ACTION (--list shows platforms and actions)")
        valid = SOCIAL_ACTIONS.get(platform, ())
        if values not in valid:
            parser.error(f"action {values!r} is not valid for platform {platform!r}; "
                         f"valid actions for {platform}: {', '.join(valid)}")
        setattr(namespace, self.dest, values)


def _print_social_table() -> None:
    print("social platforms and actions (free, Monid sft tier):")
    for platform, actions in SOCIAL_ACTIONS.items():
        print(f"  {platform:<10} {', '.join(actions)}")


def cmd_social(a):
    if getattr(a, "list_actions", False):
        _print_social_table()
        return
    platform = str(getattr(a, "platform", None) or "").strip()
    action = str(getattr(a, "action", None) or "").strip()
    if not platform or not action:
        die("social needs PLATFORM and ACTION (e.g. wi social youtube search \"query\"); --list shows the table")
    if action not in SOCIAL_ACTIONS.get(platform, ()):
        die(f"action {action!r} is not valid for platform {platform!r}; "
            f"valid actions: {', '.join(SOCIAL_ACTIONS.get(platform, ()))}")
    params = {}
    for kv in getattr(a, "param", None) or []:
        key, sep, val = str(kv).partition("=")
        if not sep or not key.strip():
            die(f"--param {kv!r}: expected key=value (e.g. --param limit=25)")
        params[key.strip()] = val.strip()
    target = getattr(a, "target", None)
    if target is not None:
        target = str(target).strip() or None
    a.platform = platform
    a.action = action
    a.target = target
    a.num = getattr(a, "num", None)
    a.params = params
    # Free calls: no cost estimate and no --yes flow; --max-cost can never be exceeded by a $0 call.
    p, data, attempts, secs = run_op("social", a, lambda p, fn: fn(a))
    mode = str(data.get("mode") or "") if isinstance(data, dict) else ""
    rows = (data.get("results") or []) if isinstance(data, dict) else (data or [])
    if mode:
        info(f"# mode: {mode}")
    deliver("social", a, p, rows, attempts, secs)


def register(sub, common):
    """Add the `social` subparser (PLATFORM ACTION [TARGET] [--list])."""
    s = sub.add_parser("social", parents=[common],
                       help="free social reads (youtube, reddit, tiktok, x, instagram) via Monid")
    s.add_argument("platform", nargs="?", choices=list(SOCIAL_ACTIONS),
                   help="platform: " + ", ".join(SOCIAL_ACTIONS))
    s.add_argument("action", nargs="?", choices=list(_ALL_ACTIONS), action=_PairAction,
                   help="action for the platform (--list shows valid pairs)")
    s.add_argument("target", nargs="?", default=None, help="query, URL, handle or id the action needs")
    s.add_argument("-n", "--num", type=int, default=None, help="results to return")
    s.add_argument("--param", action="append", type=_param_arg, metavar="K=V",
                   help="adapter option (repeatable), e.g. --param limit=25")
    s.add_argument("--list", action="store_true", dest="list_actions", help="list platforms and actions and exit")
    s.set_defaults(fn=cmd_social)
