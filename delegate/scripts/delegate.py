#!/usr/bin/env python3
"""delegate: run one task on a cheaper worker model through its native CLI.

  delegate models [--brief | <alias>]
  delegate run -m MODEL -e EFFORT [-r build|test|review] [-t read|write|exec] [-C DIR] [-T SECS] [-f FILE] < task
  delegate resume RUN_ID [-T SECS] [-f FILE] [--force] < optional follow-up
  delegate steer RUN_ID [--now] [--force] [--wait SECS] [-f FILE] < message for the running worker
  delegate runs [-n N]
  delegate doctor [--live]

The worker runs in the current directory, so it inherits the project's own
instructions. The task text is wrapped with a short worker contract and the
final report is extracted from the worker's output. Every run gets a short id
and a record under RUNS_DIR so an interrupted worker can be resumed (same CLI
session, same model, effort, tools and directory), and a running worker can be
sent a message through an inbox next to the record. Stdlib only.
"""
import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
from collections import namedtuple
from pathlib import Path

try:
    import pty
    import select
except ImportError:  # Windows has no pty
    pty = select = None

IS_WIN = os.name == "nt"
SIGKILL = getattr(signal, "SIGKILL", signal.SIGTERM)
GROUP = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if IS_WIN else {"start_new_session": True}

SKILL_DIR = Path(__file__).resolve().parent.parent
REGISTRY = Path(os.environ.get("DELEGATE_MODELS", SKILL_DIR / "models.json"))
RUNS_DIR = Path(os.environ.get("DELEGATE_RUNS_DIR", Path.home() / ".claude" / "delegate" / "runs"))
GUARD_ENV = "DELEGATE_ACTIVE"
ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07")
START, END = "=== REPORT ===", "=== END REPORT ==="
ROLE_TOOLS = {"build": "exec", "test": "exec", "review": "read"}
TOOL_RANK = {"read": 0, "write": 1, "exec": 2}
MAX_TURNS = 3  # the first run plus two resumes; beyond that start a fresh worker (context degradation)
MAX_STEERS = 3  # messages sent to one run; more means the brief was wrong, so start a fresh worker
HEARTBEAT_STALE = 20  # a running wrapper touches its heartbeat every second; older means the wrapper died
STEER_LIVE = ("claude", "opencode")  # CLIs that take a message mid-run; the others are interrupted and resumed
RUN_ID = re.compile(r"^[0-9a-f]{6}$")
STOP = threading.Event()  # set by SIGTERM/SIGINT: the wrapper stops its worker and exits
# What the previous turn looked like, worded for the worker when a session is resumed.
WHY = {"timeout": "was cut off by the time limit before it wrote a report",
       "failed": "ended with an error (for example a usage limit or a crash) before it wrote a report",
       "no-report": "ended without the required report block",
       "steered": "was interrupted by the orchestrator because new information arrived (a step may have been cut "
                  "off half-way)",
       "ok": "ended with a report"}

RULES = """---
WORKER RULES
- You are a delegated worker. An orchestrator will review your work. Do exactly the task above: no scope creep, no unrequested refactors.
- Do not commit, push, stash, reset, or otherwise change git state. No destructive commands outside the task's scope.
- If the spec is ambiguous or something blocks you, take the most conservative reasonable reading, state it in the report, and continue. Do not stop to ask questions.
- Verify by actually running things (tests, build, lint, the feature itself). Never report a check as passing unless you ran it and saw it pass.
- Plain, factual, terse. Do not paste diffs or whole files into the report."""

CONVENTIONS = "- Project conventions live in CLAUDE.md and/or AGENTS.md at the repo root (and in subfolders); read and follow them before starting."

REPORTS = {
    "build": f"""Finish with exactly one block in this format (it is machine-extracted):
{START}
STATUS: done | partial | blocked
CHANGED: one line per file: path - what changed
VERIFIED: one line per check: command -> result  (or "not run: reason")
DEVIATIONS: where you departed from the task and why, or "none"
OPEN: unresolved issues, risks, and what the reviewer should look at first, or "none"
{END}""",
    "test": f"""ROLE: tester. Do not modify non-test source files. Your job is to find real defects along the angle given, not to confirm the happy path.
Finish with exactly one block in this format (it is machine-extracted):
{START}
STATUS: done | partial | blocked
RAN: one line per command: command -> pass/fail counts
FAILURES: one entry per defect: minimal repro command | expected | actual | suspected cause (file:line if known); or "none"
ADDED: test files you created (path - purpose), or "none"
COVERED: what you exercised that held up
GAPS: what you could not test and why
{END}""",
    "review": f"""ROLE: reviewer. Do not modify any files. Read the code and report real problems with evidence.
Finish with exactly one block in this format (it is machine-extracted):
{START}
STATUS: done | partial | blocked
FINDINGS: one entry per issue: severity (high|med|low) | file:line | what is wrong | evidence or repro; or "none"
CHECKED: what you examined
NOT CHECKED: what you did not examine
{END}""",
}


def die(msg, code=2):
    print(f"delegate: {msg}", file=sys.stderr)
    sys.exit(code)


# ---------------------------------------------------------------- registry
def load_registry():
    try:
        with open(REGISTRY) as f:
            return json.load(f)["models"]
    except Exception as e:  # noqa: BLE001
        die(f"cannot read registry {REGISTRY}: {e}")


def resolve(reg, name):
    n = name.lower().strip()
    for key, m in reg.items():
        if n == key or n == m["id"].lower() or n in [a.lower() for a in m.get("aliases", [])]:
            return key, m
    die(f"unknown model '{name}'. choices: {', '.join(reg)}")


def available(m):
    return shutil.which(m["cli"]) is not None


# ---------------------------------------------------------------- process helpers
def clean(text):
    return ANSI.sub("", text).replace("\r\n", "\n").replace("\r", "\n")


def kill_group(p, sig=signal.SIGTERM):
    if IS_WIN:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)
        return
    try:
        os.killpg(p.pid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def pump(stream, buf, on_line, state):
    """Reader thread: collect a worker's output line by line; `on_line` follows it as it arrives."""
    try:
        for line in iter(stream.readline, ""):
            buf.append(line)
            if on_line:
                try:
                    on_line(line, state)
                except Exception:  # noqa: BLE001  (a parsing slip must not stop the collection)
                    pass
    except (OSError, ValueError):
        pass


def feed(p, text, keep, state):
    """Write the prompt to the worker's stdin off the main thread, so a worker that is slow to read cannot
    stall the wrapper's loop. With keep=True stdin stays open for later steering messages."""
    lock = state.get("lock")
    if lock:
        lock.acquire()
    try:
        p.stdin.write(text)
        p.stdin.flush()
        if not keep:
            p.stdin.close()
    except (OSError, ValueError):
        pass
    finally:
        if lock:
            lock.release()


def close_stdin(p, state):
    lock = state.get("lock")
    if lock and not lock.acquire(timeout=1):
        return
    try:
        state["closed"] = True
        p.stdin.close()
    except (OSError, ValueError):
        pass
    finally:
        if lock:
            lock.release()


def stop_group(p):
    """End a worker: polite first, then hard."""
    kill_group(p, signal.SIGTERM)
    try:
        p.wait(timeout=5)
    except subprocess.TimeoutExpired:
        kill_group(p, SIGKILL)
        try:
            p.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass


def run_pipe(cmd, stdin_text, env, timeout, cwd=None, ctl=None, a=None):
    """Run a worker with its output collected while it runs. Returns (rc, out, err, reason); `reason` is None
    for a worker that ended by itself, else 'timeout', 'restart' (a steering message needs the worker
    interrupted) or 'stop' (this wrapper was told to terminate)."""
    live = (a or {}).get("live")
    try:
        p = subprocess.Popen(
            cmd, stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, text=True,
            encoding="utf-8", errors="replace", cwd=cwd, **GROUP)
    except FileNotFoundError:
        return 127, "", f"{cmd[0]}: command not found", None
    state = live["state"]() if live and live.get("state") else {}
    out, err = [], []
    readers = [threading.Thread(target=pump, args=(p.stdout, out, live.get("line") if live else None, state), daemon=True),
               threading.Thread(target=pump, args=(p.stderr, err, None, state), daemon=True)]
    for t in readers:
        t.start()
    if stdin_text is not None:
        threading.Thread(target=feed, args=(p, stdin_text, bool(live and live.get("keep_stdin")), state),
                         daemon=True).start()
    deadline, reason = time.time() + timeout, None
    while p.poll() is None:
        if time.time() >= deadline:
            reason = "timeout"
        elif STOP.is_set():
            reason = "stop"
        elif ctl:
            reason = ctl.tick(p, a, state, lambda: "".join(out), lambda: "".join(err))
        if reason:
            break
        if live and live.get("settled") and not state.get("closed") and live["settled"](state):
            close_stdin(p, state)  # the worker has finished and nothing is waiting for it: let it exit
        time.sleep(0.2)
    if reason:
        stop_group(p)
    else:
        p.wait()
    for t in readers:
        t.join(timeout=5)
    o, e = "".join(out), "".join(err)
    if reason == "timeout":
        return 124, o, e + f"\n[delegate] timed out after {timeout}s", reason
    return p.returncode, o, e, reason


def run_pty(cmd, env, timeout, cwd=None, ctl=None, a=None):
    """Run under a pseudo-terminal: some CLIs print nothing when stdout is not a TTY."""
    master, slave = pty.openpty()
    try:
        p = subprocess.Popen(cmd, stdin=slave, stdout=slave, stderr=slave, env=env,
                             cwd=cwd, start_new_session=True, close_fds=True)
    except FileNotFoundError:
        os.close(master)
        os.close(slave)
        return 127, "", f"{cmd[0]}: command not found", None
    os.close(slave)
    chunks, deadline, reason = [], time.time() + timeout, None
    while True:
        left = deadline - time.time()
        if left <= 0:
            reason = "timeout"
        elif STOP.is_set():
            reason = "stop"
        elif ctl:
            reason = ctl.tick(p, a, {}, lambda: b"".join(chunks).decode("utf-8", "replace"), lambda: "")
        if reason:
            kill_group(p, signal.SIGTERM)
            time.sleep(1)
            kill_group(p, SIGKILL)
            break
        ready, _, _ = select.select([master], [], [], min(left, 0.5))
        if ready:
            try:
                data = os.read(master, 65536)
            except OSError:
                data = b""
            if not data:
                break
            chunks.append(data)
        elif p.poll() is not None:
            break
    try:
        p.wait(timeout=5)
    except subprocess.TimeoutExpired:
        kill_group(p, SIGKILL)
    os.close(master)
    out = b"".join(chunks).decode("utf-8", "replace")
    if reason == "timeout":
        return 124, out, f"[delegate] timed out after {timeout}s", reason
    return p.returncode, out, "", reason


# ---------------------------------------------------------------- adapters
# Each adapter returns a list of attempts: {"cmd", "stdin", "env", "pty"}. A later attempt runs
# only if the earlier one exited 0 with no output (some CLIs print nothing without a TTY).
def exe(name):
    return shutil.which(name) or name  # resolves .cmd/.exe shims on Windows


_PROBES = {}


def probe(cmd, timeout=30):
    """Run a short helper command (help/version/list); return combined text, '' on failure.
    Answers are remembered for the life of this process."""
    key = tuple(cmd)
    if key not in _PROBES:
        try:
            r = subprocess.run([exe(cmd[0])] + cmd[1:], capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=timeout, stdin=subprocess.DEVNULL)
            _PROBES[key] = clean(r.stdout + r.stderr)
        except Exception:  # noqa: BLE001
            _PROBES[key] = ""
    return _PROBES[key]


def attempt(cmd, stdin=None, env=None, use_pty=False, parse=None, sid=None, live=None, halt=None):
    """One way of invoking a worker CLI. `parse(out, err) -> (text, session_id, error)` turns raw output
    into the worker's final text plus the CLI's own session id; `sid` is an id known before launch.
    `live` (optional) lets a steering message reach the running worker without restarting it:
    {"send": fn(p, state, sid, text, seq) -> (ok, note), plus for a worker fed through stdin "keep_stdin",
    "state", "line" and "settled"}. `halt(sid, env)` (optional) stops the session itself, for CLIs whose agent
    loop outlives the process that started it."""
    return {"cmd": cmd, "stdin": stdin, "env": env or {}, "pty": use_pty, "parse": parse or parse_plain, "sid": sid,
            "live": live, "halt": halt}


def parse_plain(out, err):
    return out, None, ""


def json_events(out):
    """Yield the JSON objects found in `out`, one per line; anything else is skipped."""
    for line in clean(out).splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if isinstance(ev, dict):
                yield ev


def parse_codex(out, err):
    # `codex exec` prints "session id: <uuid>" in the header it writes to stderr, before any work starts,
    # so the id survives a timeout kill.
    hit = re.search(r"^session id:\s*([0-9a-fA-F-]{8,})", clean(err) + "\n" + clean(out), re.M)
    return out, (hit.group(1) if hit else None), ""


def parse_opencode(out, err):
    sid, texts, errs, seen = None, [], [], False
    for ev in json_events(out):
        seen = True
        sid = sid or ev.get("sessionID")
        if ev.get("type") == "text":
            texts.append((ev.get("part") or {}).get("text") or "")
        elif ev.get("type") == "error":
            e = ev.get("error") or {}
            errs.append(e.get("message") or json.dumps(e))
    return ("\n".join(texts) if seen else out), sid, "; ".join(errs)


def parse_agy(out, err):
    sid, deltas, last_step, final, errmsg, seen = None, [], None, None, "", False
    for ev in json_events(out):
        seen = True
        su, res = ev.get("step_update") or {}, ev.get("result") or {}
        sid = sid or ev.get("conversation_id") or su.get("conversation_id") or res.get("conversation_id") or None
        if su.get("step_type") == "agent_response" and su.get("text_delta"):
            if last_step is not None and su.get("step_index") != last_step:
                deltas.append("\n")
            last_step = su.get("step_index")
            deltas.append(su["text_delta"])
        if ev.get("event") == "result":
            final, errmsg = res.get("response"), res.get("error") or ""
    if not seen:
        return out, None, ""
    streamed = "".join(deltas)
    for cand in (final or "", streamed):  # prefer whichever holds the report
        if START in cand:
            return cand, sid, errmsg
    return (final or streamed), sid, errmsg


def parse_claude(out, err):
    """`claude -p --output-format stream-json`: the final text is the result event(s); a worker killed before
    its result is read from the assistant messages instead."""
    sid, results, texts, errs, seen = None, [], [], [], False
    for ev in json_events(out):
        seen = True
        sid = sid or ev.get("session_id")
        if ev.get("type") == "assistant":
            for c in (ev.get("message") or {}).get("content") or []:
                if isinstance(c, dict) and c.get("type") == "text" and c.get("text"):
                    texts.append(c["text"])
        elif ev.get("type") == "result":
            r = ev.get("result") if isinstance(ev.get("result"), str) else ""
            if r:
                results.append(r)
            if ev.get("is_error"):
                errs.append(r or str(ev.get("subtype") or "error"))
    if not seen:
        return out, None, ""
    return "\n".join(results or texts), sid, "; ".join(errs)


# ---- live steering: claude takes extra messages on stdin (stream-json), opencode through its service API.
def claude_msg(text):
    return json.dumps({"type": "user", "message": {"role": "user", "content": text}}) + "\n"


def claude_state():
    # last: what the worker did most recently (start | busy | result); pending: steer numbers written to stdin
    # whose replay (the worker's acknowledgement that it took the message) has not been seen yet.
    return {"lock": threading.Lock(), "last": "start", "pending": set(), "closed": False, "result_at": 0.0}


def claude_line(line, st):
    line = line.strip()
    if not line.startswith("{"):
        return
    ev = json.loads(line)
    kind = ev.get("type")
    if kind == "user" and ev.get("isReplay"):
        c = (ev.get("message") or {}).get("content")
        if isinstance(c, list):
            c = " ".join(str(b.get("text", "")) for b in c if isinstance(b, dict))
        hit = re.search(r"STEER #(\d+) FROM THE ORCHESTRATOR", str(c))
        if hit:
            st["pending"].discard(int(hit.group(1)))
        st["last"] = "busy"
    elif kind == "result":
        st["last"], st["result_at"] = "result", time.time()
    elif kind == "assistant":
        st["last"] = "busy"


def claude_settled(st):
    """True once the worker has answered everything sent to it, so stdin can close and it can exit. A steer
    whose replay never shows up (an older CLI) must not keep the worker open forever: give up after 20 s."""
    if st["last"] != "result":
        return False
    return not st["pending"] or time.time() - st["result_at"] > 20


def claude_send(p, st, sid, text, seq):
    lock = st["lock"]
    if not lock.acquire(timeout=2):
        return False, "the worker is not reading its input"
    try:
        if st["closed"] or p.stdin is None or p.stdin.closed or claude_settled(st):
            return False, "late"
        st["pending"].add(seq)
        try:
            p.stdin.write(claude_msg(text))
            p.stdin.flush()
        except (OSError, ValueError):
            st["pending"].discard(seq)
            return False, "late"
        return True, "the worker reads it at its next step"
    finally:
        lock.release()


def shim_target(shim_text):
    """The .exe an npm .cmd shim runs (`"%dp0%\\node_modules\\...\\tool.exe"   %*`), relative to the shim's folder."""
    hit = re.search(r'"%dp0%\\([^"]+?\.exe)"', shim_text, re.I)
    return hit.group(1) if hit else None


def real_exe(name):
    """On Windows an npm-installed CLI is a .cmd shim, and cmd.exe re-parses every argument it is given
    (`&`, `|`, `>` and `%VAR%` in a message would be executed or expanded, and the line is capped near 8 KB).
    When the shim only runs an .exe, run that directly."""
    path = exe(name)
    if IS_WIN and path.lower().endswith((".cmd", ".bat")):
        try:
            target = shim_target(Path(path).read_text(encoding="utf-8", errors="replace"))
        except OSError:
            target = None
        if target and (Path(path).parent / target).is_file():
            return str(Path(path).parent / target)
    return path


def cmd_safe(json_text):
    """Write the characters cmd.exe acts on as JSON \\u escapes: the same text once decoded, but inert if the
    argument ever goes through a .cmd shim."""
    for ch in "&|<>^%!":
        json_text = json_text.replace(ch, "\\u%04x" % ord(ch))
    return json_text


def opencode_api(op, sid, body=None, timeout=30):
    """Call the opencode background service through `opencode api` (needs `delegate doctor` to be green)."""
    path = real_exe("opencode")
    cmd = [path, "api", op, "--param", f"sessionID={sid}"]
    if body is not None:
        data = cmd_safe(json.dumps(body))
        if IS_WIN and path.lower().endswith((".cmd", ".bat")) and len(data) > 6000:
            return False, "the message is too long to pass through the opencode .cmd shim (about 8000 characters at most)"
        cmd += ["--data", data]
    env = dict(os.environ)
    env.pop("CLAUDECODE", None)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                           stdin=subprocess.DEVNULL, env=env)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, str(e)
    return r.returncode == 0, clean(r.stdout + r.stderr).strip()


def opencode_send(p, st, sid, text, seq):
    ok, msg = opencode_api("session.prompt", sid, {"text": text, "delivery": "steer"})
    if ok and '"data"' in msg:
        return True, "the worker reads it at its next step"
    return False, f"opencode's service refused it: {msg[:200] or 'no answer'}"


def opencode_halt(sid, env):
    """The opencode agent loop runs in its background service and survives the death of `opencode run`,
    so killing the process is not enough to stop a worker."""
    opencode_api("session.interrupt", sid)


def prompt_file(prompt):
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    path = RUNS_DIR / f"{uuid.uuid4().hex[:10]}.prompt.md"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(prompt)
    return path


# Every adapter takes ctx: {"run_id": ..., "resume": <native session id or None>, "ephemeral": bool}.
# Resuming re-applies the same model, effort and tool level: the CLIs do not carry those over.
def a_claude(m, effort, tools, prompt, ctx):
    # The session id is chosen here (--session-id), so it is known even if the worker is killed mid-run.
    sid = ctx.get("resume") or str(uuid.uuid4())
    cmd = ["claude", "-p", "--model", m["id"], "--effort", effort]
    if ctx.get("resume"):
        cmd += ["--resume", sid]
    elif ctx.get("ephemeral"):
        cmd += ["--no-session-persistence"]
        sid = None
    else:
        cmd += ["--session-id", sid, "--name", f"delegate-{ctx.get('run_id', 'run')}"]
    if tools == "read":
        cmd += ["--tools", "Read,Grep,Glob"]
    elif tools == "write":
        cmd += ["--tools", "Read,Grep,Glob,Edit,Write", "--permission-mode", "acceptEdits"]
    else:
        cmd += ["--allowedTools", "Bash,Read,Grep,Glob,Edit,Write", "--permission-mode", "acceptEdits"]
    h = probe(["claude", "--help"])
    if "--input-format" in h and "--replay-user-messages" in h:
        # Streaming input keeps stdin open, so a steering message can reach the worker while it works; the
        # replayed user messages in the output tell the wrapper when the worker has taken one.
        cmd += ["--input-format", "stream-json", "--output-format", "stream-json", "--verbose", "--replay-user-messages"]
        live = {"keep_stdin": True, "state": claude_state, "line": claude_line, "settled": claude_settled,
                "send": claude_send}
        return [attempt(cmd, stdin=claude_msg(prompt), parse=parse_claude, sid=sid, live=live)]
    return [attempt(cmd, stdin=prompt, sid=sid)]


def a_codex(m, effort, tools, prompt, ctx):
    sandbox = "read-only" if tools == "read" else "workspace-write"
    cfg = ["-c", f'model_reasoning_effort="{effort}"', "-c", 'approval_policy="never"']
    if ctx.get("resume"):  # `exec resume` has no -s; the sandbox is set through config
        cmd = ["codex", "exec", "resume", ctx["resume"], "-m", m["id"]] + cfg + \
              ["-c", f'sandbox_mode="{sandbox}"', "--skip-git-repo-check"]
    else:
        cmd = ["codex", "exec", "-m", m["id"]] + cfg + ["-s", sandbox, "--skip-git-repo-check"]
        if ctx.get("ephemeral"):
            cmd += ["--ephemeral"]
    if tools == "exec":
        cmd += ["-c", "sandbox_workspace_write.network_access=true"]
    return [attempt(cmd + ["-"], stdin=prompt, parse=parse_codex, sid=ctx.get("resume"))]


def a_opencode(m, effort, tools, prompt, ctx):
    perm = {"read": {"edit": "deny", "bash": "deny"},
            "write": {"edit": "allow", "bash": "deny"},
            "exec": {"edit": "allow", "bash": "allow"}}[tools]
    variant = m.get("variant_map", {}).get(effort, effort)
    helptext = probe(["opencode", "run", "--help"])
    if "--variant" in helptext or not helptext:
        cmd = ["opencode", "run", "-m", m["id"], "--variant", variant]
    else:  # newer opencode: provider/model#variant
        cmd = ["opencode", "run", "-m", f"{m['id']}#{variant}"]
    # JSON events carry the session id from the first event on, so a killed run is still resumable.
    if "--format" in helptext:
        cmd += ["--format", "json"]
    if ctx.get("resume"):
        cmd += ["-s", ctx["resume"]]
    else:
        if "--archived" in helptext:  # keep scripted sessions out of the user's session list
            cmd += ["--archived"]
        if "--title" in helptext:
            cmd += ["--title", f"delegate-{ctx.get('run_id', 'run')}"]
    # The brief goes in as an attached file: no argv length limit, no shell metacharacter risk.
    if ctx.get("resume"):
        msg = ("Your session is resumed. Follow the instructions in the attached file: they continue the task "
               "you were working on. Your final message must end with the report block it specifies.")
    else:
        msg = ("Carry out the task in the attached file. It holds the full instructions, the worker rules "
               "and the required report format. Your final message must end with the report block it specifies.")
    # The service API is how a message reaches a running session and how a session is stopped for real.
    api = "operation" in probe(["opencode", "api", "--help"])
    return [attempt(cmd + [msg, "-f", str(prompt_file(prompt))], env={"OPENCODE_PERMISSION": json.dumps(perm)},
                    parse=parse_opencode, sid=ctx.get("resume"),
                    live={"send": opencode_send} if api else None, halt=opencode_halt if api else None)]


def agy_slug(m, effort=None):
    """agy model slugs differ from API ids; find the one that matches."""
    tokens = re.findall(r"[A-Za-z0-9._\-]+", probe(["agy", "models"]))
    if m["id"] in tokens:
        return m["id"]
    want = [w.lower() for w in m.get("match", [])]
    hits = [t for t in tokens if want and all(w in t.lower() for w in want)]
    if effort:  # some agy builds bake the effort into the slug (e.g. gemini-3.8-flash-high)
        exact = [t for t in hits if t.lower().endswith("-" + effort.lower())]
        if exact:
            return min(exact, key=len)
    return min(hits, key=len) if hits else m["id"]


def a_agy(m, effort, tools, prompt, ctx):
    base = ["agy", "--model", agy_slug(m, effort), "--effort", effort]
    if ctx.get("resume"):
        base += ["--conversation", ctx["resume"]]
    if tools == "read":
        base += ["--mode", "plan"]
    elif tools == "write":
        base += ["--mode", "accept-edits"]
    else:
        base += ["--dangerously-skip-permissions"]
    # stream-json prints the conversation id in its first event, so a killed run is still resumable.
    base += ["--output-format", "stream-json"]
    sid = ctx.get("resume")
    return [
        attempt(base, stdin=prompt, parse=parse_agy, sid=sid),                    # non-TTY stdin => headless
        attempt(base + ["-p", prompt], parse=parse_agy, sid=sid),                 # documented print mode
        attempt(base + ["-p", prompt], use_pty=True, parse=parse_agy, sid=sid),   # POSIX only: pretend to be a terminal
    ]


ADAPTERS = {"claude": a_claude, "codex": a_codex, "opencode": a_opencode, "agy": a_agy}


# ---------------------------------------------------------------- report handling
def extract_report(text):
    text = clean(text)
    i = text.rfind(START)
    if i == -1:
        return None
    body = text[i + len(START):]
    j = body.find(END)
    return (body[:j] if j != -1 else body).strip()


def prune_logs():
    cutoff = time.time() - 14 * 86400
    try:
        for f in list(RUNS_DIR.glob("*.log")) + list(RUNS_DIR.glob("*.prompt.md")) + list(RUNS_DIR.glob("*.json")) \
                + list(RUNS_DIR.glob("*.hb")):
            if f.stat().st_mtime < cutoff:
                f.unlink()
        for d in RUNS_DIR.glob("*.steer"):
            if d.is_dir() and d.stat().st_mtime < cutoff:
                shutil.rmtree(d, ignore_errors=True)
    except OSError:
        pass


def write_log(name, cmd, prompt, rc, out, err, cwd=None, text=None):
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    path = RUNS_DIR / name
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        shown = [c if len(c) < 300 else c[:300] + "...[prompt]" for c in cmd]
        # CLIs that print JSON events get the worker's own words first, so a log is readable at a glance.
        words = f"\n## WORKER TEXT\n{text}\n" if text and text.strip() and text != out else ""
        f.write(f"# cwd: {cwd}\n# cmd: {shown}\n# rc: {rc}\n\n## PROMPT\n{prompt}\n{words}\n## STDOUT\n{out}\n\n## STDERR\n{err}\n")
    return path


# ---------------------------------------------------------------- run records
# One small JSON file per run, so a later `delegate resume RUN_ID` knows which CLI session to continue
# and with which model, effort, tools and directory.
def record_path(rid):
    return RUNS_DIR / f"{rid}.json"


def save_record(rec):
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    path = record_path(rec["run_id"])
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(rec, f, indent=2)
    os.replace(tmp, path)


def save_quiet(rec):
    """Save the record from inside the process loop: a record that cannot be written (another process has the
    file open for a moment, on Windows) must never take the worker down."""
    for _ in range(3):
        try:
            save_record(rec)
            return
        except OSError:
            time.sleep(0.1)


def load_record(rid):
    rid = (rid or "").strip().lower()
    if not RUN_ID.match(rid):
        die(f"'{rid}' is not a run id (six hex characters, printed as run=... in the header of every delegate call; "
            "`delegate runs` lists recent ones)")
    for attempt_no in range(4):  # a running wrapper replaces the file now and then: a read can land in the gap
        try:
            with open(record_path(rid), encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            time.sleep(0.15)
    die(f"no record for run {rid} (records are pruned after 14 days). Start a fresh worker instead.")


def new_run_id():
    while True:
        rid = uuid.uuid4().hex[:6]
        if not record_path(rid).exists():
            return rid


def hb_path(rid):
    return RUNS_DIR / f"{rid}.hb"


def run_state(rec):
    """'running' while a wrapper process is driving this run (it touches its heartbeat file every second),
    'lost' when the record says running but nothing has touched it for a while (the wrapper was killed),
    else 'idle'."""
    if rec.get("state") != "running":
        return "idle"
    try:
        age = time.time() - hb_path(rec["run_id"]).stat().st_mtime
    except OSError:
        return "lost"
    return "running" if age < HEARTBEAT_STALE else "lost"


def resumable(rec):
    """'yes' for an interrupted run with a session id, 'force' for a finished one, 'no' otherwise
    (including a run that is running right now: a session must not have two drivers)."""
    if not rec.get("session") or run_state(rec) == "running":
        return "no"
    return "force" if rec.get("outcome") == "ok" else "yes"


# ---------------------------------------------------------------- steering
# `delegate steer` drops a message file in RUNS_DIR/<run>.steer/; the wrapper that drives the worker
# (`delegate run` / `resume`) polls that inbox and delivers each message, then writes an .ack next to it.
STEER_FRAME = ("STEER #{n} FROM THE ORCHESTRATOR: new information arrived while you were working. It overrides the "
               "earlier instructions wherever they conflict; everything else in the task stands, including the worker "
               "rules and the report format. Apply it from your next step. Do not restart or redo finished work "
               "unless the message requires it, and do not answer this message separately: carry on with the task. "
               "In your report, say that you received this steer and what you did about it.\n\n{text}")


def frame_steer(seq, text):
    return STEER_FRAME.format(n=seq, text=text.strip())


def steer_dir(rid):
    return RUNS_DIR / f"{rid}.steer"


def post_steer(rid, text, now):
    """Queue a message for a running worker; returns its number. Safe against two senders at once."""
    d = steer_dir(rid)
    d.mkdir(parents=True, exist_ok=True)
    body = json.dumps({"text": text, "now": bool(now), "ts": int(time.time())})
    for seq in range(1, 1000):
        try:
            fd = os.open(d / f"{seq:03d}.msg", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(body)
        return seq
    die("too many steering messages queued for this run")


def read_ack(rid, seq):
    try:
        return json.loads((steer_dir(rid) / f"{seq:03d}.ack").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


class Inbox:
    """The wrapper's side of the steering inbox, plus the heartbeat that says a wrapper is alive."""

    def __init__(self, rid):
        self.rid, self.dir, self.seen, self.last_beat = rid, steer_dir(rid), set(), 0.0

    def start(self):
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            os.chmod(self.dir, 0o700)
        except OSError:
            pass
        self.beat(force=True)
        # Messages left over from an earlier invocation of this run were never meant for this one.
        for msg in self.fresh():
            self.ack(msg["seq"], how="stale", ok=False, note="the run was not running when this was sent")

    def beat(self, force=False):
        now = time.time()
        if force or now - self.last_beat >= 1:
            self.last_beat = now
            try:
                hb_path(self.rid).touch()
            except OSError:
                pass

    def fresh(self):
        """Messages not yet acknowledged, oldest first. A half-written file is skipped until the next poll."""
        found = []
        try:
            files = sorted(self.dir.glob("*.msg"))
        except OSError:
            return found
        for f in files:
            if not f.stem.isdigit() or int(f.stem) in self.seen or f.with_suffix(".ack").exists():
                continue
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(d, dict) and isinstance(d.get("text"), str) and d["text"].strip():
                found.append(dict(d, seq=int(f.stem)))
            else:
                self.ack(int(f.stem), how="refused", ok=False, note="empty or malformed message")
        return found

    def ack(self, seq, **info):
        self.seen.add(seq)
        path = self.dir / f"{seq:03d}.ack"
        try:
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(json.dumps(dict(info, seq=seq, ts=int(time.time()))), encoding="utf-8")
            os.replace(tmp, path)
        except OSError:
            pass

    def finish(self):
        """The worker is done: anything still unread was too late. Returns how many messages were not applied."""
        late = 0
        for msg in self.fresh():
            late += 1
            self.ack(msg["seq"], how="late", ok=False,
                     note="the worker had already finished, so the message was not applied")
        try:
            hb_path(self.rid).unlink()
        except OSError:
            pass
        return late


class Steer:
    """Steering for one `delegate run` / `resume` invocation. The process loop calls tick() a few times a
    second; it returns None, or 'restart' when the worker must be interrupted and resumed with a message."""

    def __init__(self, rec):
        self.rec, self.inbox, self.turn, self.restart, self.sid_tried = rec, Inbox(rec["run_id"]), 1, [], 0.0

    def session_id(self, a, get_out, get_err):
        sid = a.get("sid") if a else None
        if not sid and a:
            try:
                sid = a["parse"](get_out(), get_err())[1]
            except Exception:  # noqa: BLE001
                sid = None
        return sid

    def applied(self, seq, how, note):
        # The record goes to disk first: whoever sees the acknowledgement then also sees the updated count.
        self.rec.setdefault("steers", []).append({"n": seq, "how": how, "turn": self.turn, "at": int(time.time())})
        save_quiet(self.rec)
        self.inbox.ack(seq, how=how, ok=True, note=note, turn=self.turn)

    def remember_session(self, a, get_out, get_err):
        """Put the session id in the record as soon as the CLI has announced it, so a run whose wrapper dies
        can still be resumed (the record is otherwise only completed when the turn ends)."""
        now = time.time()
        if self.rec.get("session") or now - self.sid_tried < 3:
            return
        self.sid_tried = now
        sid = self.session_id(a, get_out, get_err)
        if sid:
            self.rec["session"] = sid
            save_quiet(self.rec)

    def tick(self, p, a, state, get_out, get_err):
        self.inbox.beat()
        self.remember_session(a, get_out, get_err)
        for msg in self.inbox.fresh():
            seq, framed = msg["seq"], frame_steer(msg["seq"], msg["text"])
            sid = self.session_id(a, get_out, get_err)
            live = a.get("live") if a else None
            if live and not msg.get("now"):
                ok, note = live["send"](p, state, sid, framed, seq)
                if ok:
                    self.applied(seq, "live", note)
                elif note == "late":
                    self.inbox.ack(seq, how="late", ok=False,
                                   note="the worker was finishing, so the message was not applied")
                else:
                    self.inbox.ack(seq, how="refused", ok=False, note=f"not delivered, the worker keeps running: {note}")
                continue
            if not sid:
                self.inbox.ack(seq, how="refused", ok=False, note="the worker has not announced its session yet; "
                                                                   "send the message again in a few seconds")
                continue
            self.restart.append(framed)
            self.applied(seq, "restart", f"the worker was interrupted and its session resumed as turn {self.turn + 1} "
                                         "with your message (the step it was in the middle of was cut off)")
            return "restart"
        return None


# ---------------------------------------------------------------- run
def build_prompt(task, role, cli):
    rules = RULES + ("\n" + CONVENTIONS if cli != "claude" else "")
    return f"TASK:\n{task.strip()}\n\n{rules}\n\n{REPORTS[role]}\n"


def build_resume_prompt(rec, follow_up, turn):
    follow = follow_up.strip() or ("Carry on from where you stopped and finish the original task. "
                                   "If the work is already complete, just write the report.")
    return (f"RESUMED SESSION, turn {turn}. This is the same task and the same session as before. "
            f"Your previous turn {WHY.get(rec.get('outcome'), 'ended')}.\n"
            "The files on disk may have changed since you last looked (you were interrupted, and others may have "
            "edited): check the current state before you rely on what you remember.\n\n"
            f"FOLLOW-UP:\n{follow}\n\n{RULES}\n\n"
            "Your report must cover the whole task so far (every file changed, every check run), not only this turn.\n"
            f"{REPORTS[rec['role']]}\n")


Outcome = namedtuple("Outcome", "cmd rc out err text sid errmsg reason")


def execute(m, effort, tools, prompt, timeout, env_extra=None, cwd=None, ctx=None, ctl=None):
    attempts = ADAPTERS[m["cli"]](m, effort, tools, prompt, ctx or {})
    base = dict(os.environ)
    base.pop("CLAUDECODE", None)  # nested `claude -p` refuses to start when this is set
    base[GUARD_ENV] = "1"
    base.update(env_extra or {})
    used, rc, out, err, text, sid, errmsg, reason = None, 1, "", "no attempt could run", "", None, "", None
    for a in attempts:
        if a["pty"] and pty is None:
            continue
        used = [exe(a["cmd"][0])] + a["cmd"][1:]
        env = dict(base, **a["env"])
        rc, out, err, reason = (run_pty(used, env, timeout, cwd, ctl, a) if a["pty"]
                                else run_pipe(used, a["stdin"], env, timeout, cwd, ctl, a))
        text, psid, errmsg = a["parse"](out, err)
        sid = None if rc == 127 else (psid or a["sid"])  # 127: the CLI never started, so no session exists
        if reason:  # the worker was killed: make sure its session is really stopped too
            if a.get("halt") and sid:
                a["halt"](sid, env)
            break
        if not (rc == 0 and not clean(text).strip()):
            break
    return Outcome(used or [m["cli"]], rc, out, err, text, sid, errmsg, reason)


def resolve_dir(arg):
    """Worker directory: -C DIR if given, else the directory this command was launched from.
    Claude Code's Bash tool launches us in Claude's own working directory, so the default is right."""
    if not arg:
        return Path.cwd()
    p = arg
    if IS_WIN:
        m = re.match(r"^/([a-zA-Z])(/.*)?$", p)  # Git Bash style /c/Users/me -> C:/Users/me
        if m:
            p = f"{m.group(1).upper()}:{m.group(2) or '/'}"
    d = Path(p).expanduser()
    if not d.is_dir():
        die(f"-C directory not found: {arg}")
    return d.resolve()


def cmd_run(args):
    if os.environ.get(GUARD_ENV):
        die("refusing to delegate from inside a delegated worker (no nested delegation).")
    reg = load_registry()
    key, m = resolve(reg, args.model)
    if not available(m):
        die(f"'{m['cli']}' CLI not found on PATH (needed for {key}). Pick another model or run: delegate doctor")
    effort = (args.effort or m["default_effort"]).lower()
    if effort not in m["efforts"]:
        die(f"effort '{effort}' not valid for {key}. choices: {' '.join(m['efforts'])}")
    role = args.role
    tools = args.tools or ROLE_TOOLS[role]
    if args.file:
        task = Path(args.file).read_text(encoding="utf-8")
    elif not sys.stdin.isatty():
        task = sys.stdin.read()
    else:
        die("no task: pipe it in (heredoc) or pass -f FILE")
    if not task.strip():
        die("empty task")
    workdir = resolve_dir(args.dir)
    prompt = build_prompt(task, role, m["cli"])
    prune_logs()
    rid = new_run_id()
    rec = {"run_id": rid, "model": key, "cli": m["cli"], "effort": effort, "tools": tools, "role": role,
           "cwd": str(workdir), "session": None, "turns": 0, "outcome": None, "rc": None, "secs": 0,
           "created": int(time.time()), "updated": int(time.time()), "logs": []}
    run_turn(rec, m, prompt, args.timeout, ctx={"run_id": rid}, turn=1)


def install_signals():
    """A termination signal stops the worker too (it runs in its own process group and would otherwise be
    orphaned), and the run is recorded as failed instead of left looking busy."""
    for name in ("SIGTERM", "SIGINT", "SIGHUP", "SIGBREAK"):
        sig = getattr(signal, name, None)
        if sig is not None:
            try:
                signal.signal(sig, lambda *_: STOP.set())
            except (OSError, ValueError):
                pass


def run_turn(rec, m, prompt, timeout, ctx, turn):
    """Run a worker turn (the first, or a resume) together with whatever steering adds to it, record it, and
    print the header and report. A steering message that needs the worker interrupted makes the next turn
    start here, inside the same call."""
    install_signals()
    steer = Steer(rec)
    steer.inbox.start()
    rid, total, started = rec["run_id"], 0, False
    try:
        while True:
            steer.turn = turn
            rec.update(state="running", pid=os.getpid(), turns=turn, updated=int(time.time()))
            save_quiet(rec)
            if not started:
                started = True
                print(f"[delegate] started run={rid} {rec['model']} turn={turn} (send it a message while it works: "
                      f"delegate steer {rid})", file=sys.stderr, flush=True)
            t0 = time.time()
            o = execute(m, rec["effort"], rec["tools"], prompt, timeout, cwd=rec["cwd"], ctx=ctx, ctl=steer)
            dt = int(time.time() - t0)
            total += dt
            log = write_log(f"{time.strftime('%Y%m%d-%H%M%S')}-{rec['model']}-{rid}-t{turn}.log",
                            o.cmd, prompt, o.rc, o.out, o.err, rec["cwd"], text=o.text)
            report = extract_report(o.text) if o.rc == 0 and not o.reason else None
            if o.reason == "stop":
                outcome = "failed"
            elif o.reason == "restart":
                outcome = "steered"
            else:
                outcome = (("ok" if report is not None else "no-report") if o.rc == 0
                           else ("timeout" if o.rc == 124 else "failed"))
            rec.update(session=o.sid or rec.get("session"), outcome=outcome, rc=o.rc,
                       secs=rec.get("secs", 0) + dt, updated=int(time.time()), logs=rec["logs"] + [str(log)])
            if o.reason == "restart" and rec.get("session"):
                follow, steer.restart = "\n\n".join(steer.restart), []
                turn += 1
                prompt = build_resume_prompt(rec, follow, turn)
                ctx = {"run_id": rid, "resume": rec["session"]}
                continue
            break
    finally:
        undelivered = steer.inbox.finish()
        rec["state"] = "idle"
        try:
            save_record(rec)
        except OSError as e:  # the report matters more than the bookkeeping
            print(f"delegate: could not save the run record: {e}", file=sys.stderr)
    dt = total
    sent = len(rec.get("steers", []))
    head = (f"[delegate] {rec['model']} e={rec['effort']} t={rec['tools']} r={rec['role']} run={rid} "
            f"turn={turn}{f' steers={sent}' if sent else ''}"
            f"{f' steer-undelivered={undelivered}' if undelivered else ''} cwd={rec['cwd']} {dt}s")
    hint = f" resumable={'yes' if resumable(rec) == 'yes' else 'no'}"
    if o.reason == "stop":
        print(f"{head} FAILED rc=130 log={log}{hint}\n(delegate was told to terminate; the worker was stopped)")
        sys.exit(130)
    if o.rc != 0:
        tail = (o.errmsg or "\n".join(clean(o.err).strip().splitlines()[-30:])
                or "\n".join(clean(o.text).strip().splitlines()[-30:])
                or "\n".join(clean(o.out).strip().splitlines()[-30:]))
        print(f"{head} FAILED rc={o.rc} log={log}{hint}\n{tail}")
        sys.exit(1)
    if report is None:
        raw = clean(o.text).strip()
        if not raw:
            raw = o.errmsg or "(no output at all from the worker; if this is agy, run: delegate doctor --live)"
        print(f"{head} NO-REPORT-BLOCK log={log}{hint}\n(worker did not emit a report block; last 4000 chars of raw output follow)\n{raw[-4000:]}")
        sys.exit(0)
    print(f"{head} ok log={log}\n{report}")


def cmd_resume(args):
    if os.environ.get(GUARD_ENV):
        die("refusing to delegate from inside a delegated worker (no nested delegation).")
    rec = load_record(args.run)
    rid = rec["run_id"]
    if run_state(rec) == "running":
        die(f"run {rid} is still running, and a session must not have two drivers. To give it new information use "
            f"`delegate steer {rid}`; otherwise wait for it to finish.")
    reg = load_registry()
    key, m = resolve(reg, rec["model"])
    if not available(m):
        die(f"'{m['cli']}' CLI not found on PATH (needed to resume run {rid}). Start a fresh worker on another model.")
    if rec["effort"] not in m["efforts"]:
        die(f"run {rid} used effort '{rec['effort']}', which {key} no longer offers. Start a fresh worker.")
    if not rec.get("session"):
        die(f"run {rid} has no session id to resume (the CLI died before printing one, or its output "
            "was not recognised). Start a fresh worker.")
    if not Path(rec["cwd"]).is_dir():
        die(f"run {rid} ran in {rec['cwd']}, which no longer exists. Start a fresh worker.")
    turn = rec.get("turns", 1) + 1
    if not args.force:
        if rec.get("outcome") == "ok":
            die(f"run {rid} already finished with a report. Resuming it replays its whole history into the next turn "
                "and anchors the worker on its earlier reading (context degradation). Default: start a fresh worker "
                "with a self-contained brief that quotes the failing repro. If you have weighed that and still want "
                "this session, pass --force.")
        if turn > MAX_TURNS:
            die(f"run {rid} has already had {rec.get('turns')} turns (limit {MAX_TURNS}). A session this long is "
                "carrying a lot of stale context: start a fresh worker from the state on disk. Pass --force to "
                "override.")
    if args.file:
        follow = Path(args.file).read_text(encoding="utf-8")
    elif not sys.stdin.isatty():
        follow = sys.stdin.read()
    else:
        follow = ""
    prompt = build_resume_prompt(rec, follow, turn)
    prune_logs()
    run_turn(rec, m, prompt, args.timeout, ctx={"run_id": rid, "resume": rec["session"]}, turn=turn)


def cmd_steer(args):
    if os.environ.get(GUARD_ENV):
        die("refusing to steer from inside a delegated worker (no nested delegation).")
    rec = load_record(args.run)
    rid = rec["run_id"]
    state = run_state(rec)
    if state != "running":
        why = ("its delegate process is gone (it was killed or the machine slept); the worker may still be running"
               if state == "lost" else f"it already ended ({rec.get('outcome')})")
        die(f"run {rid} is not running: {why}. A message can only reach a worker that is working. "
            + ("If the work matters, `delegate resume` it once you are sure it has stopped, or start a fresh worker."
               if state == "lost" else
               "Pass the information on in a fresh brief, or `delegate resume` an interrupted run."))
    if args.file:
        text = Path(args.file).read_text(encoding="utf-8")
    elif not sys.stdin.isatty():
        text = sys.stdin.read()
    else:
        die("no message: pipe it in (heredoc) or pass -f FILE")
    if not text.strip():
        die("empty message")
    if not args.force:
        queued = len([f for f in steer_dir(rid).glob("*.msg") if not f.with_suffix(".ack").exists()]) \
            if steer_dir(rid).is_dir() else 0
        if len(rec.get("steers", [])) + queued >= MAX_STEERS:
            die(f"run {rid} has already been sent {len(rec.get('steers', []))} message(s) (limit {MAX_STEERS}). A worker "
                "that needs this much correction was briefed wrongly: stop it, and start a fresh worker with a "
                "corrected brief. Pass --force to override.")
        if (args.now or rec.get("cli") not in STEER_LIVE) and rec.get("turns", 1) + 1 > MAX_TURNS:
            die(f"run {rid} is on turn {rec.get('turns')} (limit {MAX_TURNS}) and this message would have to "
                "interrupt and resume it. A session this long carries a lot of stale context: start a fresh worker "
                "from the state on disk. Pass --force to override.")
    seq = post_steer(rid, text, args.now)
    deadline, ack = time.time() + args.wait, None
    while True:
        ack = read_ack(rid, seq)
        if ack or time.time() >= deadline:
            break
        time.sleep(0.2)
    if not ack:
        if run_state(load_record(rid)) != "running":
            print(f"[delegate] steer #{seq} for run={rid} was NOT applied: the run ended before the message was picked up.")
            sys.exit(1)
        print(f"[delegate] steer #{seq} for run={rid} is queued but not yet confirmed after {args.wait}s "
              f"(the worker's delegate process picks it up within a second or two; `delegate runs` shows the state).")
        sys.exit(3)
    if ack.get("ok"):
        print(f"[delegate] steer #{seq} delivered to run={rid} ({ack.get('how')}): {ack.get('note')}")
        return
    print(f"[delegate] steer #{seq} for run={rid} was NOT applied ({ack.get('how')}): {ack.get('note')}")
    sys.exit(1)


def cmd_runs(args):
    recs = []
    try:
        for f in RUNS_DIR.glob("*.json"):
            try:
                with open(f, encoding="utf-8") as fh:
                    r = json.load(fh)
                if RUN_ID.match(str(r.get("run_id", ""))):
                    recs.append(r)
            except (OSError, ValueError):
                continue
    except OSError:
        pass
    recs.sort(key=lambda r: r.get("updated", 0), reverse=True)
    if not recs:
        print("no runs recorded")
        return
    print(f"{'run':<7} {'model':<15} {'turn':<5} {'outcome':<10} {'resume':<7} {'age':<7} cwd")
    for r in recs[:args.n]:
        age = int(time.time() - r.get("updated", 0))
        ago = f"{age // 3600}h" if age >= 3600 else f"{age // 60}m"
        st = run_state(r)
        shown = {"running": "running", "lost": "lost"}.get(st, str(r.get("outcome")))
        print(f"{r['run_id']:<7} {r.get('model', '?'):<15} {r.get('turns', 0):<5} {shown:<10} "
              f"{resumable(r):<7} {ago:<7} {r.get('cwd', '')}")
    print("resume: yes = interrupted, can resume; force = finished with a report, needs --force; no = no session id "
          "or still running")
    print("running = a worker is working (delegate steer RUN sends it a message); lost = its delegate process died "
          "without finishing")


# ---------------------------------------------------------------- models
def fmt_row(key, m):
    effs = " ".join(e + ("*" if e == m["default_effort"] else "") for e in m["efforts"])
    return f"{key:<15} {effs:<34} {m['ctx']:<7} {m['brief']}"


def steer_summary(m):
    if m["cli"] in STEER_LIVE:
        return ("live: the message reaches the worker at its next step; --now interrupts the step in progress "
                "and resumes the session instead")
    return "interrupt and resume: the step in progress is cut off and the session resumes with the message"


def cmd_models(args):
    reg = load_registry()
    if args.alias:
        key, m = resolve(reg, args.alias)
        print(f"{key}  ({m['cli']} -> {m['id']})  ctx {m['ctx']}")
        print("efforts: " + " ".join(e + ("*" if e == m["default_effort"] else "") for e in m["efforts"]) + "   (* default)")
        print("use: " + m["brief"])
        print("steer: " + steer_summary(m))
        print("notes:\n" + "\n".join(f"  - {n}" for n in m["notes"]))
        print("bench:\n" + "\n".join(f"  - {b}" for b in m["bench"]))
        return
    ok = {k: m for k, m in reg.items() if available(m)}
    missing = [f"{k} (needs '{m['cli']}')" for k, m in reg.items() if k not in ok]
    print(f"{'alias':<15} {'efforts (*=default)':<34} {'ctx':<7} use")
    for k, m in ok.items():
        print(fmt_row(k, m))
    if missing:
        print("not installed: " + ", ".join(missing))
    if not args.brief:
        print("details: delegate models <alias>")


# ---------------------------------------------------------------- doctor
def cmd_doctor(args):
    reg = load_registry()
    bad = 0
    for key, m in reg.items():
        cli = m["cli"]
        path = shutil.which(cli)
        if not path:
            print(f"FAIL {key}: '{cli}' not on PATH")
            bad += 1
            continue
        ver = probe([cli, "--version"]).strip().splitlines()
        notes = [ver[0] if ver else "version ?"]
        warn = []
        if cli == "opencode":
            listing = probe(["opencode", "models"], 60)
            if m["id"] not in listing:
                cands = [l for l in listing.splitlines() if "deepseek" in l.lower() and "flash" in l.lower()]
                warn.append(f"model id '{m['id']}' not in `opencode models`" + (f"; candidates: {', '.join(cands[:5])}" if cands else ""))
            runhelp = probe(["opencode", "run", "--help"])
            if "--file" not in runhelp:
                warn.append("opencode run lacks --file")
            if "--session" not in runhelp or "--format" not in runhelp:
                warn.append("resume unavailable: opencode run lacks --session/--format")
            if "operation" in probe(["opencode", "api", "--help"]):
                notes.append("steer: live (service api)")
            else:
                notes.append("steer: restart only (`opencode api` missing); a timed-out worker may keep running in the service")
        elif cli == "agy":
            notes.append(f"slug={agy_slug(m)}")
            h = probe(["agy", "--help"])
            if "--effort" not in h:
                warn.append("agy lacks --effort (needs v1.1.5+)")
            if "--conversation" not in h or "--output-format" not in h:
                warn.append("resume unavailable: agy lacks --conversation/--output-format")
            notes.append("steer: interrupt + resume")
            if pty is None:
                notes.append("no PTY fallback on this OS")
        elif cli == "claude":
            h = probe(["claude", "--help"])
            if "--effort" not in h:
                warn.append("claude lacks --effort")
            if "--session-id" not in h or "--resume" not in h:
                warn.append("resume unavailable: claude lacks --session-id/--resume")
            if "--input-format" in h and "--replay-user-messages" in h:
                notes.append("steer: live (stream-json input)")
            else:
                notes.append("steer: restart only (claude lacks --input-format/--replay-user-messages)")
        elif cli == "codex":
            if "--sandbox" not in probe(["codex", "exec", "--help"]):
                warn.append("codex exec lacks --sandbox")
            if "resume" not in probe(["codex", "exec", "resume", "--help"]).lower():
                warn.append("resume unavailable: codex exec has no `resume` subcommand")
            notes.append("steer: interrupt + resume")
        if args.live:
            o = execute(m, m["efforts"][0], "read", "Reply with the single word OK.", 180, ctx={"ephemeral": True})
            if o.rc != 0 or "OK" not in clean(o.text):
                warn.append(f"live ping failed rc={o.rc}: {(clean(o.err) or clean(o.text)).strip()[-200:] or 'no output'}")
            else:
                notes.append("live ping ok" + ("" if o.sid or m["cli"] == "claude" else "; no session id seen (resume would be unavailable)"))
        bad += bool(warn)
        print(f"{'WARN' if warn else 'ok  '} {key}: {path} | {' | '.join(notes)}" + "".join(f"\n       ! {w}" for w in warn))
    sys.exit(1 if bad else 0)


# ---------------------------------------------------------------- main
def main():
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    ap = argparse.ArgumentParser(prog="delegate")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("-m", "--model", required=True)
    r.add_argument("-e", "--effort")
    r.add_argument("-r", "--role", choices=list(REPORTS), default="build")
    r.add_argument("-t", "--tools", choices=list(TOOL_RANK))
    r.add_argument("-T", "--timeout", type=int, default=1500)
    r.add_argument("-C", "--dir", help="directory the worker runs in (default: the current directory)")
    r.add_argument("-f", "--file")
    r.set_defaults(fn=cmd_run)
    rs = sub.add_parser("resume", help="continue an interrupted worker session (same model, effort, tools, directory)")
    rs.add_argument("run", help="run id from the header of an earlier delegate call (run=...)")
    rs.add_argument("-T", "--timeout", type=int, default=1500)
    rs.add_argument("-f", "--file", help="read the follow-up instructions from FILE instead of stdin")
    rs.add_argument("--force", action="store_true",
                    help="resume a run that already finished with a report, or one past the turn limit")
    rs.set_defaults(fn=cmd_resume)
    st = sub.add_parser("steer", help="send a message to a worker that is working (needs its run id)")
    st.add_argument("run", help="run id (run=... in the header, or the 'started run=...' line printed on stderr)")
    st.add_argument("-f", "--file", help="read the message from FILE instead of stdin")
    st.add_argument("--now", action="store_true",
                    help="interrupt the step in progress and resume the session with the message, instead of "
                         "delivering it at the worker's next step")
    st.add_argument("--wait", type=int, default=30, help="seconds to wait for confirmation of delivery (default 30)")
    st.add_argument("--force", action="store_true", help="ignore the limits on messages per run and on turns")
    st.set_defaults(fn=cmd_steer)
    ru = sub.add_parser("runs", help="list recent runs, which are running, and whether they can be resumed")
    ru.add_argument("-n", type=int, default=10)
    ru.set_defaults(fn=cmd_runs)
    mo = sub.add_parser("models")
    mo.add_argument("alias", nargs="?")
    mo.add_argument("--brief", action="store_true")
    mo.set_defaults(fn=cmd_models)
    d = sub.add_parser("doctor")
    d.add_argument("--live", action="store_true", help="send a trivial prompt to each worker (one trivial call per worker)")
    d.set_defaults(fn=cmd_doctor)
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
