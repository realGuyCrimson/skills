"""Offline tests: fake CLIs on PATH record how they were called. Run: python3 tests/test_delegate.py

POSIX only (the fakes are executable scripts found through PATH). On Windows run it inside WSL."""
import json
import os
import re
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "delegate.py"
LAUNCHER = SCRIPT.with_name("delegate")

FAKE = r'''#!/usr/bin/env python3
import json, os, sys, time, uuid
name = os.path.basename(sys.argv[0])
rec = os.environ["FAKE_REC"]
args = sys.argv[1:]


def out(s, err=False):
    stream = sys.stderr if err else sys.stdout
    stream.write(s)
    stream.flush()


if args[:1] == ["--version"]:
    print(name + " 9.9.9"); sys.exit(0)
if name == "agy" and args[:1] == ["models"]:
    print("".join("gemini-helium-%s  Gemini Helium (%s)\n" % (e, e) for e in ("low", "medium", "high", "xhigh"))
          + "gemini-3.1-pro-low  Gemini 3.1 Pro (Low)"); sys.exit(0)
if name == "opencode" and args[:2] == ["run", "--help"]:
    print("--variant  model variant\n--format  output format\n--archived\n--title\n--session  session id\n--file\n--agent"); sys.exit(0)
if "--help" in args:
    print("--effort --variant --conversation --output-format --settings operation"); sys.exit(0)
mode = os.environ.get("FAKE_MODE", "ok")
resumed = "--conversation" in args or (name == "opencode" and "-s" in args)


def after(flag):
    return args[args.index(flag) + 1] if flag in args else None


# `opencode api <operation> --param sessionID=... --data JSON`: the service API the wrapper steers and stops sessions with.
if name == "opencode" and args[:1] == ["api"]:
    sid = next(a.split("=", 1)[1] for a in args if a.startswith("sessionID="))
    data = json.loads(after("--data")) if "--data" in args else None
    with open(rec + ".api", "a") as f:
        f.write(json.dumps({"op": args[1], "sid": sid, "data": data}) + "\n")
    print(json.dumps({"data": {"id": "msg_x", "sessionID": sid}} if args[1] == "session.prompt" else {"interrupted": True}))
    sys.exit(int(os.environ.get("FAKE_API_RC", "0")))


def report_with(seen=()):
    return "=== REPORT ===\nSTATUS: done\nCHANGED: a.py - x\n" + "".join("SAW: %s\n" % s for s in seen) + "=== END REPORT ==="


REPORT = report_with()


def announce_pid():  # written once the worker has announced its session, so a test knows steering can start
    with open(rec + ".pid", "a") as f:
        f.write("%s %d\n" % (name, os.getpid()))


stdin = "" if sys.stdin.isatty() else sys.stdin.read()
attached = open(args[args.index("-f") + 1], encoding="utf-8").read() if "-f" in args else None
with open(rec, "a") as f:
    f.write(json.dumps({"name": name, "args": args, "stdin": stdin, "file": attached, "cwd": os.getcwd(), "env": {k: os.environ.get(k) for k in ("DELEGATE_ACTIVE","CLAUDECODE")}}) + "\n")
if mode == "tty-only" and not sys.stdout.isatty():
    sys.exit(0)


# Each CLI announces its session id the way the real one does, before doing any work.
as_json = after("--format") == "json" or after("--output-format") == "stream-json"
if name == "opencode" and as_json:
    sid = after("-s") or "ses_fake" + uuid.uuid4().hex[:6]
    out(json.dumps({"type": "step_start", "sessionID": sid, "part": {}}) + "\n")
elif name == "agy" and as_json:
    sid = after("--conversation") or str(uuid.uuid4())
    out(json.dumps({"event": "init", "conversation_id": sid, "init": {}}) + "\n")


announce_pid()


def emit(text):
    """The worker's final message, in the shape this CLI prints it."""
    if name == "opencode" and as_json:
        out(json.dumps({"type": "text", "sessionID": sid, "part": {"type": "text", "text": text}}) + "\n")
    elif name == "agy" and as_json:
        out(json.dumps({"event": "step_update", "step_update": {"conversation_id": sid, "step_index": 2, "state": "DONE",
                        "step_type": "agent_response", "text_delta": text}}) + "\n")
        out(json.dumps({"event": "result", "result": {"conversation_id": sid, "status": "SUCCESS", "response": text}}) + "\n")
    else:
        out(text + "\n")


if mode == "steerable" and not resumed:  # a worker that is busy for a few seconds and can be steered
    if name == "opencode" and as_json:
        seen = []
        for _ in range(30):
            time.sleep(0.2)
            try:
                calls = [json.loads(l) for l in open(rec + ".api").read().splitlines() if l]
            except OSError:
                calls = []
            mine = [c for c in calls if c["sid"] == sid]
            if any(c["op"] == "session.interrupt" for c in mine):
                sys.exit(0)  # interrupted through the service: the agent loop stops
            seen = [c["data"]["text"].split("\n\n", 1)[-1] for c in mine if c["op"] == "session.prompt"]
        emit("working...\n" + report_with(seen)); sys.exit(0)
    time.sleep(30); sys.exit(0)  # agy takes nothing mid-run: the wrapper has to interrupt it
if mode == "fail":
    if name == "agy" and as_json:
        out(json.dumps({"event": "result", "result": {"conversation_id": "", "status": "ERROR", "response": "",
                        "error": "usage limit reached"}}) + "\n")
    if name == "opencode" and as_json:
        out(json.dumps({"type": "error", "sessionID": sid, "error": {"message": "usage limit reached"}}) + "\n")
    sys.stderr.write("boom: bad flag\n"); sys.exit(3)
if mode == "noreport":
    emit("I did the thing"); sys.exit(0)
if mode == "silent-after-init":  # a session started, then nothing came back (agy after an unpromptable permission)
    sys.stderr.write("no output produced: a tool needed a permission\n"); sys.exit(0)
if mode == "timeout":
    time.sleep(30); sys.exit(0)
if as_json:
    emit("working...\n" + REPORT)
else:
    out("\x1b[32mworking...\x1b[0m\n" + REPORT + "\n")
'''


class T(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.bin = Path(cls.tmp.name) / "bin"
        cls.bin.mkdir()
        os.environ["XDG_CONFIG_HOME"] = str(Path(cls.tmp.name) / "config")
        for n in ("opencode", "agy"):
            p = cls.bin / n
            p.write_text(FAKE)
            p.chmod(p.stat().st_mode | stat.S_IEXEC)
        cls.rec = Path(cls.tmp.name) / "rec.jsonl"
        cls.runs = Path(cls.tmp.name) / "runs"

    def env(self, mode="ok", extra=None):
        e = dict(os.environ, PATH=f"{self.bin}:{os.environ['PATH']}", FAKE_REC=str(self.rec),
                 FAKE_MODE=mode, DELEGATE_RUNS_DIR=str(self.runs))
        e.pop("DELEGATE_ACTIVE", None)
        e["CLAUDECODE"] = "1"
        e.update(extra or {})
        return e

    def reset(self):
        for suffix in ("", ".api", ".steers", ".pid"):
            Path(str(self.rec) + suffix).write_text("")

    def run_d(self, *args, task="do it", mode="ok", env=None, cwd=None):
        self.reset()
        r = subprocess.run([sys.executable, str(SCRIPT), *args], input=task, capture_output=True, text=True,
                           env=self.env(mode, env), cwd=cwd, timeout=180)
        return r, self.calls()

    def calls(self):
        return [json.loads(l) for l in self.rec.read_text().splitlines() if l]

    def jsonl(self, suffix):
        return [json.loads(l) for l in Path(str(self.rec) + suffix).read_text().splitlines() if l]

    def start_d(self, *args, task="do it", mode="steerable"):
        """Start `delegate run` in the background and wait for its 'started run=ID' line; returns (process, run id)."""
        self.reset()
        p = subprocess.Popen([sys.executable, str(SCRIPT), *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, env=self.env(mode))
        p.stdin.write(task)
        p.stdin.close()
        p.stdin = None  # communicate() must not try to flush a closed pipe
        line = p.stderr.readline()
        hit = re.search(r"started run=([0-9a-f]{6})", line)
        self.assertTrue(hit, f"no 'started' line, got: {line!r}")
        self.addCleanup(lambda: p.poll() is None and p.kill())
        return p, hit.group(1)

    def steer_d(self, rid, text, *args):
        return subprocess.run([sys.executable, str(SCRIPT), "steer", rid, *args], input=text, capture_output=True,
                              text=True, env=self.env())

    def finish_d(self, p):
        out, err = p.communicate(timeout=90)
        return p.returncode, out, err

    def record(self, r):
        rid = re.search(r"run=([0-9a-f]{6})", r.stdout).group(1)
        return rid, json.loads((self.runs / f"{rid}.json").read_text())

    def interrupted(self, model, *extra, **kw):
        """Start a run whose worker is killed by the 1s timeout; return (run id, record, calls)."""
        r, c = self.run_d("run", "-m", model, "-e", "low", "-T", "1", *extra, mode="timeout", **kw)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("FAILED rc=124", r.stdout)
        rid, rec = self.record(r)
        return rid, rec, c

    def agent_file(self, tools):
        return Path(os.environ["XDG_CONFIG_HOME"]) / "opencode" / "agents" / f"delegate-{tools}.md"

    def denied(self, args):
        return json.loads(args[args.index("--settings") + 1])["permissions"]["deny"]

    def test_worker_environment_and_brief(self):
        r, c = self.run_d("run", "-m", "deepseek", "-e", "low")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("STATUS: done", r.stdout)
        self.assertNotIn("working", r.stdout)
        self.assertIsNone(c[0]["env"]["CLAUDECODE"])
        self.assertEqual(c[0]["env"]["DELEGATE_ACTIVE"], "1")
        self.assertIn("CLAUDE.md", c[0]["file"])
        self.assertNotIn("--agent", c[0]["args"])  # build is exec: opencode's default agent

    def test_only_the_two_workers_remain(self):
        for gone in ("haiku", "gpt-luna", "codex", "gpt"):
            r, c = self.run_d("run", "-m", gone, "-e", "low")
            self.assertEqual(r.returncode, 2, gone)
            self.assertIn("choices: gemini, deepseek", r.stderr)
            self.assertEqual(c, [])

    def test_opencode_tool_levels_are_agents(self):
        for level, role in (("read", "review"), ("write", "build")):
            _, c = self.run_d("run", "-m", "deepseek", "-e", "low", "-r", role, "-t", level)
            a = c[0]["args"]
            self.assertEqual(a[a.index("--agent") + 1], f"delegate-{level}")
            self.assertTrue(self.agent_file(level).is_file(), level)
        self.assertIn('action: "*", resource: "*", effect: deny', self.agent_file("read").read_text())
        self.assertIn("action: shell", self.agent_file("write").read_text())
        self.agent_file("read").write_text("tampered")
        self.run_d("run", "-m", "deepseek", "-e", "low", "-t", "read")
        self.assertIn("effect: deny", self.agent_file("read").read_text())  # refreshed

    def test_opencode_without_agent_flag_refuses_restricted_levels(self):
        stub = self.bin / "opencode"
        keep = stub.read_text()
        try:
            stub.write_text(keep.replace("\\n--agent", ""))
            r, c = self.run_d("run", "-m", "deepseek", "-e", "low", "-t", "read")
        finally:
            stub.write_text(keep)
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("cannot be enforced", r.stderr)
        self.assertEqual(c, [])

    def test_agy_tool_levels(self):
        _, c = self.run_d("run", "-m", "gemini", "-e", "low", "-t", "read")
        self.assertEqual(self.denied(c[0]["args"]), ["write_file(*)", "command(*)"])
        self.assertNotIn("--mode", c[0]["args"])  # plan mode lets files be written
        _, c = self.run_d("run", "-m", "gemini", "-e", "low", "-t", "write")
        self.assertEqual(self.denied(c[0]["args"]), ["command(*)"])
        self.assertEqual(c[0]["args"][c[0]["args"].index("--mode") + 1], "accept-edits")
        _, c = self.run_d("run", "-m", "gemini", "-e", "low", "-t", "exec")
        self.assertIn("--dangerously-skip-permissions", c[0]["args"])
        self.assertNotIn("--settings", c[0]["args"])

    def test_a_started_session_is_not_run_again_when_it_returns_nothing(self):
        r, c = self.run_d("run", "-m", "gemini", "-e", "low", mode="silent-after-init")
        self.assertEqual(len(c), 1, r.stdout)
        self.assertIn("NO-REPORT-BLOCK", r.stdout)
        self.assertIn("a tool needed a permission", r.stdout)

    def test_browse_and_media_roles(self):
        _, c = self.run_d("run", "-m", "deepseek", "-e", "low", "-r", "browse")
        self.assertIn("ROLE: browser operator", c[0]["file"])
        self.assertNotIn("--agent", c[0]["args"])  # needs a shell for browser-harness
        _, c = self.run_d("run", "-m", "gemini", "-e", "low", "-r", "media")
        self.assertIn("ROLE: media analyst", c[0]["stdin"])
        self.assertIn("write_file(*)", self.denied(c[0]["args"]))

    def test_read_only_review_gets_the_diff(self):
        wd = Path(self.tmp.name) / "repo"
        wd.mkdir(exist_ok=True)
        git = lambda *a: subprocess.run(["git", "-C", str(wd), *a], check=True, capture_output=True)
        git("init", "-q")
        (wd / "calc.py").write_text("return sum(xs)\n")
        git("add", "calc.py")  # staged only: the tests never commit
        (wd / "calc.py").write_text("return sum(xs[1:])\n")
        (wd / "new.py").write_text("x = 1\n")
        r, c = self.run_d("run", "-m", "gemini", "-e", "low", "-r", "review", "-C", str(wd))
        rid, _ = self.record(r)
        diff = self.runs / f"{rid}.diff"
        self.assertIn(str(diff), c[0]["stdin"])
        text = diff.read_text()
        self.assertIn("+return sum(xs[1:])", text)
        self.assertIn("?? new.py", text)
        for args in (("-r", "build"), ("-r", "review", "-t", "exec")):  # not a read-only review: no diff note
            _, c = self.run_d("run", "-m", "gemini", "-e", "low", "-C", str(wd), *args)
            self.assertNotIn("UNCOMMITTED CHANGES", c[0]["stdin"])

    def test_opencode(self):
        reg = json.loads((SCRIPT.parent.parent / "models.json").read_text())["models"]["deepseek"]
        r, c = self.run_d("run", "-m", "deepseek", "-e", "max", "-t", "write")
        self.assertIn("STATUS: done", r.stdout)  # report pulled out of the JSON events
        a = c[0]["args"]
        self.assertEqual(a[:5], ["run", "-m", reg["id"], "--variant", "max"])
        self.assertEqual(a[a.index("--agent") + 1], "delegate-write")
        self.assertEqual(a[-2], "-f")
        self.assertTrue(c[0]["file"].startswith("TASK:\ndo it"))
        self.assertNotIn("TASK:", " ".join(a[:-2]))  # brief is not in argv

    def test_agy_slug_and_args(self):
        r, c = self.run_d("run", "-m", "gemini", "-e", "medium", "-t", "read")
        self.assertIn("STATUS: done", r.stdout)  # report pulled out of the stream-json events
        a = c[0]["args"]
        self.assertEqual(a[:4], ["--model", "gemini-helium-medium", "--effort", "medium"])
        self.assertEqual(a[a.index("--output-format") + 1], "stream-json")
        self.assertNotIn("-p", a)  # headless via stdin first
        self.assertTrue(c[0]["stdin"].startswith("TASK:"))
        _, c = self.run_d("run", "-m", "gemini", "-t", "read")  # no -e: default_effort picks the slug
        self.assertEqual(c[-1]["args"][:4], ["--model", "gemini-helium-high", "--effort", "high"])

    def test_agy_pty_fallback(self):
        r, c = self.run_d("run", "-m", "gemini", "-e", "low", mode="tty-only")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("STATUS: done", r.stdout)
        self.assertEqual(len(c), 3)  # stdin (empty), -p (empty), PTY -p
        self.assertIn("-p", c[1]["args"])
        self.assertIn("-p", c[2]["args"])

    def test_bad_effort(self):
        r, _ = self.run_d("run", "-m", "gemini", "-e", "max")
        self.assertEqual(r.returncode, 2)
        self.assertIn("choices: low medium high xhigh", r.stderr)

    def test_unknown_model(self):
        r, _ = self.run_d("run", "-m", "nope", "-e", "low")
        self.assertEqual(r.returncode, 2)

    def test_failure_and_noreport(self):
        r, _ = self.run_d("run", "-m", "deepseek", "-e", "low", mode="fail")
        self.assertEqual(r.returncode, 1)
        self.assertIn("FAILED rc=3", r.stdout)
        self.assertIn("usage limit reached", r.stdout)
        r, _ = self.run_d("run", "-m", "gemini", "-e", "low", mode="noreport")
        self.assertEqual(r.returncode, 0)
        self.assertIn("NO-REPORT-BLOCK", r.stdout)

    def test_error_message_surfaces_for_json_clis(self):
        for model in ("gemini", "deepseek"):
            r, _ = self.run_d("run", "-m", model, "-e", "low", mode="fail")
            self.assertEqual(r.returncode, 1, model)
            self.assertIn("FAILED rc=3", r.stdout)
            self.assertIn("usage limit reached", r.stdout, model)

    def test_recursion_guard(self):
        r, c = self.run_d("run", "-m", "deepseek", "-e", "low", env={"DELEGATE_ACTIVE": "1"})
        self.assertEqual(r.returncode, 2)
        self.assertEqual(c, [])
        r, c = self.run_d("resume", "abcdef", env={"DELEGATE_ACTIVE": "1"})
        self.assertEqual(r.returncode, 2)
        self.assertEqual(c, [])

    def test_models_brief_and_missing_cli(self):
        # hide agy by shrinking PATH to the fake bin minus agy
        (self.bin / "agy").rename(self.bin / "agy.off")
        try:
            e = dict(os.environ, PATH=f"{self.bin}:/usr/bin:/bin")
            r = subprocess.run([sys.executable, str(SCRIPT), "models", "--brief"], capture_output=True, text=True, env=e)
            self.assertIn("deepseek", r.stdout)
            self.assertNotIn("\ngemini", r.stdout)
            self.assertIn("not installed: gemini", r.stdout)
        finally:
            (self.bin / "agy.off").rename(self.bin / "agy")

    def test_workdir_default_and_explicit(self):
        wd = Path(self.tmp.name) / "proj dir"
        wd.mkdir(exist_ok=True)
        r, c = self.run_d("run", "-m", "gemini", "-e", "low")
        self.assertEqual(os.path.realpath(c[0]["cwd"]), os.path.realpath(os.getcwd()))
        self.assertIn(f"cwd={os.getcwd()}", r.stdout)
        for m in ("deepseek", "gemini"):
            r, c = self.run_d("run", "-m", m, "-e", "low", "-C", str(wd))
            self.assertEqual(os.path.realpath(c[0]["cwd"]), os.path.realpath(wd), m)
            self.assertIn("cwd=" + str(wd.resolve()), r.stdout)
        r, c = self.run_d("run", "-m", "gemini", "-e", "low", "-C", str(wd / "missing"))
        self.assertEqual(r.returncode, 2)
        self.assertEqual(c, [])

    def test_launcher(self):
        e = dict(os.environ, PATH=f"{self.bin}:{os.environ['PATH']}")
        r = subprocess.run(["bash", str(LAUNCHER), "models", "--brief"], capture_output=True, text=True, env=e)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("deepseek", r.stdout)
        r = subprocess.run(["bash", str(LAUNCHER), "run", "-m", "gemini", "-e", "low"], input="x", capture_output=True, text=True,
                           env=dict(e, FAKE_REC=str(self.rec), DELEGATE_RUNS_DIR=str(Path(self.tmp.name) / "runs2")))
        self.assertIn("STATUS: done", r.stdout)

    def test_models_card_and_doctor(self):
        e = dict(os.environ, PATH=f"{self.bin}:{os.environ['PATH']}")
        r = subprocess.run([sys.executable, str(SCRIPT), "models", "gemini"], capture_output=True, text=True, env=e)
        self.assertIn("SWE-Marathon", r.stdout)
        self.assertNotIn("$$", r.stdout)
        r = subprocess.run([sys.executable, str(SCRIPT), "doctor"], capture_output=True, text=True, env=dict(e, FAKE_REC=str(self.rec)))
        self.assertIn("deepseek", r.stdout)
        self.assertNotIn("resume unavailable", r.stdout)
        self.assertNotIn("cannot be enforced", r.stdout)

    # ------------------------------------------------------------ run records and resume
    def test_header_has_run_id_and_record(self):
        r, c = self.run_d("run", "-m", "deepseek", "-e", "low", "-t", "write", "-r", "build")
        rid, rec = self.record(r)
        self.assertIn(f"run={rid} turn=1", r.stdout)
        self.assertNotIn("resumable", r.stdout)  # a finished run does not advertise resume
        a = c[0]["args"]
        self.assertEqual(a[a.index("--title") + 1], f"delegate-{rid}")
        self.assertEqual((rec["model"], rec["effort"], rec["tools"], rec["role"], rec["outcome"], rec["turns"]),
                         ("deepseek", "low", "write", "build", "ok", 1))
        self.assertEqual(oct((self.runs / f"{rid}.json").stat().st_mode & 0o777), "0o600")

    def test_resume_after_timeout(self):
        rid, rec, _ = self.interrupted("gemini", "-t", "write")
        self.assertEqual(rec["outcome"], "timeout")
        r, c = self.run_d("resume", rid, task="Prioritise the failing migration test.")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"run={rid} turn=2", r.stdout)
        self.assertIn("STATUS: done", r.stdout)
        a = c[0]["args"]
        self.assertEqual(a[:4], ["--model", "gemini-helium-low", "--effort", "low"])
        self.assertEqual(a[a.index("--conversation") + 1], rec["session"])
        self.assertEqual(self.denied(a), ["command(*)"])  # tool level re-applied, not widened
        s = c[0]["stdin"]
        self.assertIn("RESUMED SESSION, turn 2", s)
        self.assertIn("time limit", s)
        self.assertIn("FOLLOW-UP:\nPrioritise the failing migration test.", s)
        self.assertIn("=== REPORT ===", s)
        self.assertIn("WORKER RULES", s)
        self.assertEqual(json.loads((self.runs / f"{rid}.json").read_text())["turns"], 2)

    def test_resume_default_followup_and_run_in_original_cwd(self):
        wd = Path(self.tmp.name) / "resume dir"
        wd.mkdir(exist_ok=True)
        rid, _, _ = self.interrupted("gemini", "-C", str(wd))
        other = Path(self.tmp.name) / "elsewhere"
        other.mkdir(exist_ok=True)
        r, c = self.run_d("resume", rid, task="", cwd=str(other))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(os.path.realpath(c[0]["cwd"]), os.path.realpath(wd))
        self.assertIn("Carry on from where you stopped", c[0]["stdin"])

    def test_resume_opencode(self):
        r, c = self.run_d("run", "-m", "deepseek", "-e", "low", "-T", "1", "-t", "write", mode="timeout")
        self.assertIn("FAILED rc=124", r.stdout)
        self.assertIn("resumable=yes", r.stdout)
        rid, rec = self.record(r)
        first = c[0]["args"]
        self.assertEqual(first[first.index("--format") + 1], "json")
        self.assertIn("--archived", first)
        self.assertEqual(first[first.index("--title") + 1], f"delegate-{rid}")
        self.assertTrue(rec["session"].startswith("ses_fake"))  # from the first JSON event, before the kill
        r, c = self.run_d("resume", rid, task="carry on")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("STATUS: done", r.stdout)
        a = c[0]["args"]
        self.assertEqual(a[a.index("-s") + 1], rec["session"])
        self.assertNotIn("--archived", a)
        self.assertEqual(a[-2], "-f")
        self.assertEqual(a[a.index("--agent") + 1], "delegate-write")
        self.assertIn("FOLLOW-UP:\ncarry on", c[0]["file"])
        self.assertIn("resumed", " ".join(a[:-2]))

    def test_resume_agy(self):
        rid, rec, _ = self.interrupted("gemini", "-t", "read")
        self.assertRegex(rec["session"], r"^[0-9a-f-]{36}$")  # from the init event, before the kill
        r, c = self.run_d("resume", rid, task="go on")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("STATUS: done", r.stdout)
        a = c[0]["args"]
        self.assertEqual(a[a.index("--conversation") + 1], rec["session"])
        self.assertEqual(self.denied(a), ["write_file(*)", "command(*)"])
        self.assertEqual(a[a.index("--output-format") + 1], "stream-json")
        self.assertIn("FOLLOW-UP:\ngo on", c[0]["stdin"])

    def test_no_report_block_is_resumable(self):
        r, _ = self.run_d("run", "-m", "gemini", "-e", "low", mode="noreport")
        self.assertIn("NO-REPORT-BLOCK", r.stdout)
        self.assertIn("resumable=yes", r.stdout)
        rid, rec = self.record(r)
        self.assertEqual(rec["outcome"], "no-report")
        r, c = self.run_d("resume", rid, task="Write the report block now.")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("STATUS: done", r.stdout)
        self.assertIn("ended without the required report block", c[0]["stdin"])
        self.assertIn("FOLLOW-UP:\nWrite the report block now.", c[0]["stdin"])

    def test_finished_run_needs_force(self):
        r, _ = self.run_d("run", "-m", "gemini", "-e", "low")
        rid, _ = self.record(r)
        r, c = self.run_d("resume", rid)
        self.assertEqual(r.returncode, 2)
        self.assertIn("already finished with a report", r.stderr)
        self.assertIn("--force", r.stderr)
        self.assertEqual(c, [])
        r, c = self.run_d("resume", rid, "--force")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("turn=2", r.stdout)
        self.assertEqual(len(c), 1)

    def test_turn_limit_needs_force(self):
        rid, _, _ = self.interrupted("gemini")
        for turn in (2, 3):
            r, _ = self.run_d("resume", rid, "-T", "1", mode="timeout")
            self.assertEqual(r.returncode, 1)
            self.assertIn(f"turn={turn}", r.stdout)
        r, c = self.run_d("resume", rid, mode="timeout")
        self.assertEqual(r.returncode, 2)
        self.assertIn("limit 3", r.stderr)
        self.assertEqual(c, [])
        r, c = self.run_d("resume", rid, "--force")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("turn=4", r.stdout)

    def test_resume_bad_ids_and_missing_session(self):
        r, c = self.run_d("resume", "../etc/passwd")
        self.assertEqual(r.returncode, 2)
        self.assertIn("not a run id", r.stderr)
        r, c = self.run_d("resume", "ffffff")
        self.assertEqual(r.returncode, 2)
        self.assertIn("no record for run ffffff", r.stderr)
        self.assertEqual(c, [])
        # a run whose CLI never printed a session id cannot be resumed
        r, _ = self.run_d("run", "-m", "gemini", "-e", "low", mode="fail")
        rid, rec = self.record(r)
        rec["session"] = None
        (self.runs / f"{rid}.json").write_text(json.dumps(rec))
        r, c = self.run_d("resume", rid)
        self.assertEqual(r.returncode, 2)
        self.assertIn("no session id", r.stderr)
        self.assertEqual(c, [])

    def test_resume_unknown_cwd(self):
        wd = Path(self.tmp.name) / "vanishing"
        wd.mkdir(exist_ok=True)
        rid, _, _ = self.interrupted("gemini", "-C", str(wd))
        wd.rmdir()
        r, c = self.run_d("resume", rid)
        self.assertEqual(r.returncode, 2)
        self.assertIn("no longer exists", r.stderr)
        self.assertEqual(c, [])

    def test_runs_listing(self):
        rid, _, _ = self.interrupted("gemini")
        r, _ = self.run_d("runs", "-n", "50")
        self.assertEqual(r.returncode, 0, r.stderr)
        line = next(l for l in r.stdout.splitlines() if l.startswith(rid))
        self.assertIn("timeout", line)
        self.assertIn("yes", line)

    def test_doctor_flags_missing_resume_support(self):
        e = dict(os.environ, PATH=f"{self.bin}:{os.environ['PATH']}", FAKE_REC=str(self.rec))
        stub = self.bin / "agy"
        keep = stub.read_text()
        try:
            stub.write_text(keep.replace("--conversation --output-format ", ""))
            r = subprocess.run([sys.executable, str(SCRIPT), "doctor"], capture_output=True, text=True, env=e)
            self.assertIn("resume unavailable: agy lacks --conversation/--output-format", r.stdout)
        finally:
            stub.write_text(keep)

    # ------------------------------------------------------------ steering
    def worker_up(self):
        """Wait until the worker has announced its session (the fakes write their pid right after)."""
        for _ in range(100):
            if Path(str(self.rec) + ".pid").read_text().strip():
                break
            time.sleep(0.1)
        time.sleep(0.3)

    def cmd_d(self, *args):
        """Run a delegate command without resetting the fakes' bookkeeping (a worker may be running)."""
        return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True,
                              env=self.env(), stdin=subprocess.DEVNULL)

    def fake_running(self, rid, **fields):
        self.runs.mkdir(parents=True, exist_ok=True)
        rec = {"run_id": rid, "model": "gemini", "cli": "agy", "effort": "low", "tools": "write", "role": "build",
               "cwd": "/tmp", "session": "sess", "turns": 1, "outcome": None, "state": "running", "steers": [], "logs": []}
        rec.update(fields)
        (self.runs / f"{rid}.json").write_text(json.dumps(rec))
        (self.runs / f"{rid}.hb").write_text("")

    def pid_lines(self):
        return [l for l in Path(str(self.rec) + ".pid").read_text().splitlines() if l]

    def test_steer_agy_interrupts_and_resumes(self):
        p, rid = self.start_d("run", "-m", "gemini", "-e", "low", "-t", "read")
        self.worker_up()
        s = self.steer_d(rid, "Only look at src/api.")
        self.assertEqual(s.returncode, 0, s.stdout + s.stderr)
        self.assertIn("(restart)", s.stdout)
        self.assertIn("turn 2", s.stdout)
        rc, out, err = self.finish_d(p)
        self.assertEqual(rc, 0, out + err)
        self.assertIn("turn=2 steers=1", out)
        c = self.calls()
        self.assertEqual(len(c), 2)
        rec = json.loads((self.runs / f"{rid}.json").read_text())
        self.assertEqual(c[1]["args"][c[1]["args"].index("--conversation") + 1], rec["session"])
        s2 = c[1]["stdin"]
        for part in ("RESUMED SESSION, turn 2", "interrupted by the orchestrator", "STEER #1 FROM THE ORCHESTRATOR",
                     "Only look at src/api.", "=== REPORT ==="):
            self.assertIn(part, s2)
        with self.assertRaises(ProcessLookupError):  # the interrupted worker is really gone
            os.kill(int(self.pid_lines()[0].split()[1]), 0)

    def test_steer_opencode_live_through_the_service_api(self):
        p, rid = self.start_d("run", "-m", "deepseek", "-e", "low", "-t", "write")
        self.worker_up()
        s = self.steer_d(rid, "Skip the flaky integration test.")
        self.assertEqual(s.returncode, 0, s.stdout + s.stderr)
        self.assertIn("(live)", s.stdout)
        rc, out, err = self.finish_d(p)
        self.assertEqual(rc, 0, out + err)
        self.assertIn("turn=1 steers=1", out)
        self.assertIn("SAW: Skip the flaky integration test.", out)
        api = self.jsonl(".api")
        self.assertEqual([x["op"] for x in api], ["session.prompt"])
        self.assertEqual(api[0]["data"]["delivery"], "steer")
        self.assertIn("STEER #1 FROM THE ORCHESTRATOR", api[0]["data"]["text"])
        self.assertEqual(len(self.calls()), 1)  # delivered to the running process, nothing restarted
        self.assertIn("say that you received this steer", api[0]["data"]["text"])
        rec = json.loads((self.runs / f"{rid}.json").read_text())
        self.assertEqual([(x["n"], x["how"]) for x in rec["steers"]], [(1, "live")])
        self.assertEqual(rec["state"], "idle")
        self.assertFalse((self.runs / f"{rid}.hb").exists())

    def test_steer_now_opencode_stops_the_session_then_resumes_it(self):
        p, rid = self.start_d("run", "-m", "deepseek", "-e", "low", "-t", "write")
        self.worker_up()
        s = self.steer_d(rid, "Abandon the refactor.", "--now")
        self.assertIn("(restart)", s.stdout)
        rc, out, err = self.finish_d(p)
        self.assertEqual(rc, 0, out + err)
        self.assertIn("turn=2 steers=1", out)
        rec = json.loads((self.runs / f"{rid}.json").read_text())
        self.assertEqual([(x["op"], x["sid"]) for x in self.jsonl(".api")], [("session.interrupt", rec["session"])])
        c = self.calls()
        self.assertEqual(c[1]["args"][c[1]["args"].index("-s") + 1], rec["session"])
        self.assertIn("Abandon the refactor.", c[1]["file"])

    def test_timeout_stops_the_opencode_session_in_the_service(self):
        # the agent loop lives in opencode's background service and survives the death of `opencode run`
        r, _ = self.run_d("run", "-m", "deepseek", "-e", "low", "-T", "1", mode="timeout")
        self.assertIn("FAILED rc=124", r.stdout)
        _, rec = self.record(r)
        self.assertEqual([(x["op"], x["sid"]) for x in self.jsonl(".api")], [("session.interrupt", rec["session"])])

    def test_opencode_without_the_api_still_runs(self):
        stub = self.bin / "opencode"
        keep = stub.read_text()
        try:
            stub.write_text(keep.replace(" operation\"", "\""))
            r, _ = self.run_d("run", "-m", "deepseek", "-e", "low", "-T", "1", mode="timeout")
        finally:
            stub.write_text(keep)
        self.assertIn("FAILED rc=124", r.stdout)
        self.assertEqual(self.jsonl(".api"), [])

    def test_steer_refusals(self):
        r = self.cmd_d("steer", "ffffff")
        self.assertEqual(r.returncode, 2)
        self.assertIn("no record for run ffffff", r.stderr)
        r = self.cmd_d("steer", "../etc/passwd")
        self.assertIn("not a run id", r.stderr)
        r, _ = self.run_d("run", "-m", "gemini", "-e", "low")
        rid, _ = self.record(r)
        s = self.steer_d(rid, "too late")
        self.assertEqual(s.returncode, 2)
        self.assertIn("not running", s.stderr)
        self.assertIn("already ended (ok)", s.stderr)
        p, rid = self.start_d("run", "-m", "deepseek", "-e", "low")
        self.worker_up()
        s = self.steer_d(rid, "  \n")
        self.assertEqual(s.returncode, 2)
        self.assertIn("empty message", s.stderr)
        self.assertEqual(self.finish_d(p)[0], 0)

    def test_steer_message_limit(self):
        p, rid = self.start_d("run", "-m", "deepseek", "-e", "low")
        self.worker_up()
        for i in range(3):
            s = self.steer_d(rid, f"note {i}")
            self.assertEqual(s.returncode, 0, s.stdout + s.stderr)
        s = self.steer_d(rid, "one too many")
        self.assertEqual(s.returncode, 2)
        self.assertIn("limit 3", s.stderr)
        s = self.steer_d(rid, "forced", "--force")
        self.assertEqual(s.returncode, 0, s.stdout + s.stderr)
        rc, out, err = self.finish_d(p)
        self.assertIn("steers=4", out)
        self.assertIn("SAW: forced", out)

    def test_steer_guards_on_fabricated_records(self):
        rid = "a1b2c3"
        self.fake_running(rid, turns=3)  # an agy run on its last allowed turn: a steer would need a restart
        s = self.steer_d(rid, "x", "--wait", "0")
        self.assertEqual(s.returncode, 2)
        self.assertIn("limit 3", s.stderr)
        self.assertIn("interrupt and resume", s.stderr)
        s = self.steer_d(rid, "x", "--force", "--wait", "0")  # nobody is polling the inbox: queued, unconfirmed
        self.assertEqual(s.returncode, 3, s.stdout + s.stderr)
        self.assertIn("queued but not yet confirmed", s.stdout)
        old = time.time() - 600  # a heartbeat that stopped: the wrapper is gone
        os.utime(self.runs / f"{rid}.hb", (old, old))
        s = self.steer_d(rid, "x")
        self.assertEqual(s.returncode, 2)
        self.assertIn("process is gone", s.stderr)
        r = self.cmd_d("runs", "-n", "50")
        self.assertRegex(next(l for l in r.stdout.splitlines() if l.startswith(rid)), r"lost")

    def test_runs_shows_running_and_resume_waits(self):
        p, rid = self.start_d("run", "-m", "deepseek", "-e", "low")
        self.worker_up()
        r = self.cmd_d("runs", "-n", "50")
        line = next(l for l in r.stdout.splitlines() if l.startswith(rid))
        self.assertIn("running", line)
        r = self.cmd_d("resume", rid, "--force")
        self.assertEqual(r.returncode, 2)
        self.assertIn("still running", r.stderr)
        self.assertIn(f"delegate steer {rid}", r.stderr)
        self.assertEqual(self.finish_d(p)[0], 0)

    def test_sigterm_stops_the_worker_and_marks_the_run_failed(self):
        p, rid = self.start_d("run", "-m", "gemini", "-e", "low")
        self.worker_up()
        pid = int(self.pid_lines()[0].split()[1])
        p.send_signal(signal.SIGTERM)
        rc, out, err = self.finish_d(p)
        self.assertEqual(rc, 130, out + err)
        self.assertIn("FAILED rc=130", out)
        time.sleep(0.3)
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)
        rec = json.loads((self.runs / f"{rid}.json").read_text())
        self.assertEqual((rec["state"], rec["outcome"]), ("idle", "failed"))
        self.assertFalse((self.runs / f"{rid}.hb").exists())

    def test_models_card_and_doctor_mention_steering(self):
        e = dict(os.environ, PATH=f"{self.bin}:{os.environ['PATH']}", FAKE_REC=str(self.rec))
        card = lambda m: subprocess.run([sys.executable, str(SCRIPT), "models", m], capture_output=True, text=True, env=e).stdout
        self.assertIn("steer: live", card("deepseek"))
        self.assertIn("steer: interrupt and resume", card("gemini"))
        r = subprocess.run([sys.executable, str(SCRIPT), "doctor"], capture_output=True, text=True, env=e)
        self.assertIn("steer: interrupt + resume", r.stdout)
        self.assertIn("steer: live (service api)", r.stdout)

    # unit tests of the pieces, importing the script as a module
    @classmethod
    def module(cls):
        import importlib.util
        spec = importlib.util.spec_from_file_location("delegate_mod", SCRIPT)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mod.RUNS_DIR = Path(cls.tmp.name) / "unit-runs"
        return mod

    def test_message_text_is_inert_when_a_cmd_shim_passes_it_on(self):
        # On Windows opencode is an npm .cmd shim and cmd.exe acts on & | > < ^ % in its arguments.
        d = self.module()
        shim = '@ECHO off\nSETLOCAL\nCALL :find_dp0\n"%dp0%\\node_modules\\@opencode\\cli\\bin\\opencode.exe"   %*\n'
        self.assertEqual(d.shim_target(shim), "node_modules\\@opencode\\cli\\bin\\opencode.exe")
        self.assertIsNone(d.shim_target('"%_prog%"  "%dp0%\\node_modules\\@openai\\codex\\bin\\codex.js" %*'))
        body = {"text": 'a & b | c > d < e ^ f %PATH% !x! "q" C:\\dir\\ caf\u00e9\nline 2', "delivery": "steer"}
        safe = d.cmd_safe(json.dumps(body))
        for ch in "&|<>^%!":
            self.assertNotIn(ch, safe)
        self.assertEqual(json.loads(safe), body)  # the worker still receives exactly what was written

    def test_inbox_acks_stale_and_late_messages(self):
        d = self.module()
        rid = "0a0b0c"
        d.post_steer(rid, "sent while nothing ran", False)
        inbox = d.Inbox(rid)
        inbox.start()
        self.assertEqual(d.read_ack(rid, 1)["how"], "stale")
        self.assertEqual(inbox.fresh(), [])
        n = d.post_steer(rid, "arrives as the worker ends", False)
        self.assertEqual(n, 2)
        self.assertEqual([m["seq"] for m in inbox.fresh()], [2])
        self.assertEqual(inbox.finish(), 1)
        ack = d.read_ack(rid, 2)
        self.assertEqual((ack["how"], ack["ok"]), ("late", False))
        self.assertFalse(d.hb_path(rid).exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
