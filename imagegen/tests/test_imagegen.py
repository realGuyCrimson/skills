"""Tests for scripts/imagegen.py.

No network and no real agy: the Antigravity path uses a fake agy script and the
Pollinations path uses a local http.server.
"""

from __future__ import annotations

import base64
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "imagegen.py"
sys.path.insert(0, str(ROOT / "scripts"))

import imagegen  # noqa: E402

# A 1x1 JPEG.
JPEG_BYTES = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0a"
    "HBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/2wBDAQkJCQwLDBgNDRgyIRwhMjIyMjIy"
    "MjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjL/wAARCAABAAEDASIA"
    "AhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQA"
    "AAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3"
    "ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWm"
    "p6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEA"
    "AwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSEx"
    "BhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElK"
    "U1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3"
    "uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwDkKKKK"
    "8U/TD//Z"
)

FAKE_AGY = r'''import json
import os
import secrets
import sys
import time
from pathlib import Path

JPEG = __JPEG__


def append(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(text)


def main():
    argv = sys.argv[1:]
    scenario = Path(os.environ["FAKE_AGY_SCENARIO"])
    append(scenario / "argv.jsonl", json.dumps(argv) + "\n")

    if argv[:1] == ["models"]:
        print("fake-image-low\tFake Image (Low)")
        print("fake-image-high\tFake Image (High)")
        return 0

    raw = sys.stdin.buffer.read().decode("utf-8")
    append(scenario / "stdin.txt", raw + "\n===ATTEMPT===\n")

    counter = scenario / "attempts.txt"
    try:  # concurrent runs share this file and may see it half-written
        attempts = int(counter.read_text() or 0) if counter.exists() else 0
        counter.write_text(str(attempts + 1))
    except (OSError, ValueError):
        attempts = 0

    mode = os.environ.get("FAKE_AGY_MODE", "success")
    if mode == "sleep":
        time.sleep(float(os.environ.get("FAKE_AGY_SLEEP", "30")))

    lines = raw.splitlines()
    index = next(
        i for i, line in enumerate(lines)
        if line.startswith("Call generate_image exactly once")
    )
    args = json.loads(lines[index + 1])
    prompt = args["Prompt"]
    image_name = args["ImageName"]

    home = Path(os.environ["IMAGEGEN_AGY_HOME"])
    cid = "main-" + secrets.token_hex(6)
    subcid = "sub-" + secrets.token_hex(6)

    sys.stdout.reconfigure(encoding="utf-8")

    if mode == "success":
        brain = home / "brain" / cid
        brain.mkdir(parents=True, exist_ok=True)
        (brain / (image_name + "_" + str(int(time.time() * 1000)) + ".jpg")).write_bytes(JPEG)

    error = None
    content = None
    if mode == "quota":
        error = "image generation quota exceeded for this account"
    elif mode == "other":
        error = "the model refused this request for safety reasons"
    elif mode == "aborted":
        error = "tool execution aborted"

    echo = os.environ.get("FAKE_AGY_ECHO_PROMPT") == "1"
    if echo and error:
        error = error + ': the request was "' + prompt + '"'

    transcript = home / "brain" / subcid / ".system_generated" / "logs" / "transcript_full.jsonl"
    transcript.parent.mkdir(parents=True, exist_ok=True)
    with transcript.open("w", encoding="utf-8") as handle:
        handle.write(json.dumps({
            "step_index": 2,
            "source": "MODEL",
            "type": "PLANNER_RESPONSE",
            "status": "DONE",
            "tool_calls": [{"name": "generate_image", "args": args}],
        }, ensure_ascii=False) + "\n")
        if error:
            handle.write(json.dumps({
                "step_index": 3,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "ERROR",
                "error": error,
                "content": "Encountered error in step execution: " + error,
            }, ensure_ascii=False) + "\n")

    if os.environ.get("FAKE_AGY_MAIN_QUOTA") == "1":
        main_transcript = (home / "brain" / cid / ".system_generated" / "logs"
                           / "transcript_full.jsonl")
        main_transcript.parent.mkdir(parents=True, exist_ok=True)
        with main_transcript.open("w", encoding="utf-8") as handle:
            handle.write(json.dumps({
                "step_index": 4,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "ERROR",
                "error": "image generation quota exceeded for this account",
                "content": "Encountered error in step execution: quota exceeded",
            }, ensure_ascii=False) + "\n")

    print(json.dumps({"event": "init", "conversation_id": cid}))
    print(json.dumps({
        "event": "step_update",
        "step_update": {
            "step_index": 3,
            "state": "DONE",
            "step_type": "subagent",
            "subagent_info": {"subagents": [{
                "type_name": "image-generator",
                "conversation_id": subcid,
            }]},
        },
    }))
    if mode == "empty":
        response = ""
    elif mode == "waiting":
        response = "I am waiting for the subagent to finish."
    elif echo:
        response = "The request was:\n" + prompt
    else:
        response = error or "Completed successfully."
    print(json.dumps({
        "event": "result",
        "result": {
            "conversation_id": cid,
            "status": "SUCCESS",
            "response": response,
            "error": error,
        },
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''.replace("__JPEG__", repr(JPEG_BYTES))


class FakePollinations:
    def __init__(self, mode: str = "ok"):
        state = {"mode": mode, "count": 0, "paths": []}
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                state["count"] += 1
                state["paths"].append(self.path)
                if state["mode"] == "402_once" and state["count"] == 1:
                    body = b'{"code":"FREE_LIMIT"}'
                    self.send_response(402)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Retry-After", "0")
                else:
                    body = JPEG_BYTES
                    self.send_response(200)
                    self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)
                self.close_connection = True

            def log_message(self, *args):
                pass

        self.state = state
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


class ImageGenTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="imagegen-test-"))
        self.scenario = self.tmp / "scenario"
        self.scenario.mkdir()
        self.home = self.tmp / "agyhome"
        self.home.mkdir()
        self.fake = self.tmp / "fake_agy.py"
        self.fake.write_text(FAKE_AGY, encoding="utf-8")
        self.env = os.environ.copy()
        for key in list(self.env):
            if key.startswith("IMAGEGEN_") or key.startswith("FAKE_AGY_"):
                self.env.pop(key)
        self.env["IMAGEGEN_AGY_BIN"] = str(self.fake)
        self.env["IMAGEGEN_AGY_HOME"] = str(self.home)
        self.env["FAKE_AGY_SCENARIO"] = str(self.scenario)
        self.servers: list[FakePollinations] = []

    def tearDown(self):
        for server in self.servers:
            server.close()
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_cli(self, *args, env=None, timeout=90):
        merged = self.env.copy()
        if env:
            merged.update(env)
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            cwd=self.tmp,
            env=merged,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=timeout,
        )

    def pollinations(self, mode="ok") -> FakePollinations:
        server = FakePollinations(mode)
        self.servers.append(server)
        self.env["IMAGEGEN_POLLINATIONS_BASE"] = server.base
        return server

    def attempts(self) -> int:
        path = self.scenario / "attempts.txt"
        return int(path.read_text()) if path.exists() else 0

    # -- Antigravity ----------------------------------------------------

    def test_success(self):
        result = self.run_cli("a mug", "--provider", "antigravity", "--out", "out.jpg", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["provider"], "antigravity")
        self.assertEqual((payload["width"], payload["height"]), (1, 1))
        saved = Path(payload["path"])
        self.assertTrue(saved.is_file())
        self.assertEqual(saved.read_bytes()[:3], b"\xff\xd8\xff")
        self.assertEqual(payload["notes"], [])
        argv = json.loads((self.scenario / "argv.jsonl").read_text().splitlines()[-1])
        self.assertIn("--model", argv)
        self.assertIn("fake-image-low", argv)
        self.assertIn("--effort", argv)
        self.assertIn("low", argv)

    def test_quota_falls_back_to_pollinations(self):
        server = self.pollinations()
        self.env["FAKE_AGY_MODE"] = "quota"
        result = self.run_cli("a mug", "--aspect", "16:9", "--out", "out.jpg", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["provider"], "pollinations")
        self.assertTrue(Path(payload["path"]).is_file())
        self.assertEqual(server.state["count"], 1)
        query = urllib.parse.parse_qs(urllib.parse.urlparse(server.state["paths"][0]).query)
        self.assertEqual(query["width"], ["1024"])
        self.assertEqual(query["height"], ["576"])
        notes = " ".join(payload["notes"]).lower()
        self.assertIn("quota", notes)
        self.assertIn("weaker", notes)
        self.assertIn("logo", notes)
        self.assertIn("publicly", notes)

    def test_quota_with_ref_exits_3(self):
        self.pollinations()
        self.env["FAKE_AGY_MODE"] = "quota"
        (self.tmp / "sub").mkdir()
        ref = self.tmp / "sub" / ".." / "ref.jpg"
        ref.write_bytes(JPEG_BYTES)
        result = self.run_cli(
            "a mug", "--ref", str(ref), "--out", "out.jpg", "--json"
        )
        self.assertEqual(result.returncode, 3, result.stderr)
        payload = json.loads(result.stdout)
        self.assertFalse(payload["ok"])
        self.assertIn("text-to-image", payload["error"])
        self.assertEqual(self.servers[0].state["count"], 0)
        argv = json.loads((self.scenario / "argv.jsonl").read_text().splitlines()[-1])
        self.assertIn("--add-dir", argv)
        add_dir = argv[argv.index("--add-dir") + 1]
        self.assertEqual(add_dir, str(self.tmp))

    def test_quota_antigravity_exits_3(self):
        self.pollinations()
        self.env["FAKE_AGY_MODE"] = "quota"
        result = self.run_cli(
            "a mug", "--provider", "antigravity", "--out", "out.jpg", "--json"
        )
        self.assertEqual(result.returncode, 3, result.stderr)
        payload = json.loads(result.stdout)
        self.assertIn("never falls back", payload["error"])
        self.assertEqual(self.servers[0].state["count"], 0)

    def test_other_error_does_not_fall_back(self):
        server = self.pollinations()
        self.env["FAKE_AGY_MODE"] = "other"
        result = self.run_cli("a mug", "--out", "out.jpg", "--json")
        self.assertEqual(result.returncode, 1, result.stderr)
        payload = json.loads(result.stdout)
        self.assertFalse(payload["ok"])
        self.assertIn("safety", payload["error"])
        self.assertIn("pollinations", payload["error"])
        self.assertEqual(server.state["count"], 0)
        self.assertEqual(self.attempts(), 1)

    def test_aborted_retries_once(self):
        self.env["FAKE_AGY_MODE"] = "aborted"
        result = self.run_cli(
            "a mug", "--provider", "antigravity", "--out", "out.jpg", "--json"
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(self.attempts(), 2)

    def test_short_prompt_leaves_error_text_intact(self):
        self.env["FAKE_AGY_MODE"] = "quota"
        result = self.run_cli("a", "--provider", "antigravity", "--out", "out.jpg", "--json")
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertIn("image generation quota exceeded", json.loads(result.stdout)["error"])

    def test_prompt_quota_words_not_classified_as_quota(self):
        server = self.pollinations()
        self.env["FAKE_AGY_MODE"] = "other"
        self.env["FAKE_AGY_ECHO_PROMPT"] = "1"
        prompt = 'a poster that says "quota exceeded" in red'
        result = self.run_cli(prompt, "--out", "out.jpg", "--json")
        self.assertEqual(result.returncode, 1, result.stderr)
        payload = json.loads(result.stdout)
        self.assertIn("safety", payload["error"])
        self.assertEqual(server.state["count"], 0)
        self.assertEqual(self.attempts(), 1)

    def test_refusal_quoting_429_quota_prompt_stays_refusal(self):
        server = self.pollinations()
        self.env["FAKE_AGY_MODE"] = "other"
        self.env["FAKE_AGY_ECHO_PROMPT"] = "1"
        prompt = 'a sign reading "429 quota exceeded" and "HTTP 429 Too Many Requests"'
        result = self.run_cli(prompt, "--out", "out.jpg", "--json")
        self.assertEqual(result.returncode, 1, result.stderr)
        payload = json.loads(result.stdout)
        self.assertIn("safety", payload["error"])
        self.assertEqual(server.state["count"], 0)
        self.assertEqual(self.attempts(), 1)

    def test_quota_only_in_main_transcript_falls_back(self):
        server = self.pollinations()
        self.env["FAKE_AGY_MODE"] = "nofile"
        self.env["FAKE_AGY_MAIN_QUOTA"] = "1"
        result = self.run_cli("a mug", "--out", "out.jpg", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["provider"], "pollinations")
        notes = " ".join(payload["notes"]).lower()
        self.assertIn("quota", notes)
        self.assertIn("exceeded", notes)
        self.assertEqual(server.state["count"], 1)

    def test_quota_message_includes_error_text(self):
        self.pollinations()
        self.env["FAKE_AGY_MODE"] = "quota"
        result = self.run_cli(
            "a mug", "--provider", "antigravity", "--out", "out.jpg", "--json"
        )
        self.assertEqual(result.returncode, 3, result.stderr)
        payload = json.loads(result.stdout)
        self.assertIn("image generation quota exceeded", payload["error"])

    def test_waiting_response_retries_once(self):
        self.env["FAKE_AGY_MODE"] = "waiting"
        result = self.run_cli(
            "a mug", "--provider", "antigravity", "--out", "out.jpg", "--json"
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(self.attempts(), 2)

    def test_empty_error_retries_once(self):
        self.env["FAKE_AGY_MODE"] = "empty"
        result = self.run_cli(
            "a mug", "--provider", "antigravity", "--out", "out.jpg", "--json"
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(self.attempts(), 2)

    def test_timeout_retries_once_without_hanging(self):
        self.env["FAKE_AGY_MODE"] = "sleep"
        self.env["FAKE_AGY_SLEEP"] = "60"
        started = time.monotonic()
        result = self.run_cli(
            "a mug", "--provider", "antigravity", "--timeout", "1",
            "--out", "out.jpg", "--json", timeout=60,
        )
        elapsed = time.monotonic() - started
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(self.attempts(), 2)
        self.assertLess(elapsed, 30)

    def test_success_without_file_is_failure(self):
        self.env["FAKE_AGY_MODE"] = "nofile"
        result = self.run_cli(
            "a mug", "--provider", "antigravity", "--out", "out.jpg", "--json"
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        payload = json.loads(result.stdout)
        self.assertFalse(payload["ok"])

    def test_prompt_reaches_fake_agy_unchanged(self):
        prompt = 'He said "hello"\nsecond line, café 日本語 ☕'
        result = self.run_cli(
            prompt, "--provider", "antigravity", "--out", "out.jpg", "--json"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        sent = (self.scenario / "stdin.txt").read_text(encoding="utf-8")
        self.assertIn('"Prompt": ' + json.dumps(prompt, ensure_ascii=False), sent)
        self.assertIn('"ImageName": "img_', sent)
        self.assertNotIn(prompt, sent)  # newlines must be JSON-escaped
        self.assertIn("\\nsecond line", sent)

    # -- Saving ---------------------------------------------------------

    def test_no_overwrite_without_force(self):
        self.env["FAKE_AGY_MODE"] = "success"
        out = self.tmp / "keep.jpg"
        first = self.run_cli("a", "--provider", "antigravity", "--out", str(out), "--json")
        self.assertEqual(first.returncode, 0, first.stderr)
        second = self.run_cli("a", "--provider", "antigravity", "--out", str(out), "--json")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(Path(json.loads(first.stdout)["path"]), out)
        self.assertEqual(Path(json.loads(second.stdout)["path"]), self.tmp / "keep-2.jpg")
        third = self.run_cli(
            "a", "--provider", "antigravity", "--out", str(out), "--force", "--json"
        )
        self.assertEqual(Path(json.loads(third.stdout)["path"]), out)

    def test_out_is_directory_with_force(self):
        self.env["FAKE_AGY_MODE"] = "success"
        out = self.tmp / "outdir"
        out.mkdir()
        result = self.run_cli(
            "a", "--provider", "antigravity", "--out", str(out), "--force"
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("error:", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_non_ascii_out_path_text_mode(self):
        self.env["FAKE_AGY_MODE"] = "success"
        self.env.pop("PYTHONIOENCODING", None)
        self.env.pop("PYTHONUTF8", None)
        out = self.tmp / "画像-☕.jpg"
        result = self.run_cli("a", "--provider", "antigravity", "--out", str(out))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(str(out), result.stdout)
        self.assertTrue(out.is_file())

    def test_invalid_utf8_prompt_file_is_failure(self):
        bad = self.tmp / "prompt.txt"
        bad.write_bytes(b"caf\xe9 in latin-1")
        result = self.run_cli("--prompt-file", str(bad), "--json")
        self.assertEqual(result.returncode, 1)
        payload = json.loads(result.stdout)
        self.assertIn("UTF-8", payload["error"])

    # -- Parsing --------------------------------------------------------

    def test_parse_stream_ignores_non_object_lines(self):
        stdout = "\n".join([
            "[]",
            "42",
            '"just a string"',
            "null",
            json.dumps({"event": "init", "conversation_id": ["not", "a", "cid"]}),
            json.dumps({"event": "init", "conversation_id": "bad cid"}),
            json.dumps({"event": "init", "conversation_id": "good-cid"}),
            json.dumps({"event": "step_update", "step_update": "wrong"}),
            json.dumps({"event": "step_update", "step_update": {"subagent_info": []}}),
            json.dumps({"event": "step_update",
                        "step_update": {"subagent_info": {"subagents": "wrong"}}}),
            json.dumps({"event": "step_update", "step_update": {"subagent_info": {
                "subagents": [{"conversation_id": "sub cid"}]}}}),
            json.dumps({"event": "step_update", "step_update": {"subagent_info": {
                "subagents": [{"conversation_id": "sub-cid"}]}}}),
            json.dumps({"event": "result", "result": [1, 2]}),
            json.dumps({"event": "result", "result": {"error": "boom"}}),
        ])
        cid, subcid, result = imagegen._parse_stream(stdout)
        self.assertEqual(cid, "good-cid")
        self.assertEqual(subcid, "sub-cid")
        self.assertEqual(result, {"error": "boom"})

    def test_transcript_reader_ignores_non_object_lines(self):
        cid = "main-test"
        path = (self.home / "brain" / cid / ".system_generated" / "logs"
                / "transcript_full.jsonl")
        path.parent.mkdir(parents=True)
        path.write_text(
            "[]\n42\nnull\n\"text\"\n"
            + json.dumps({"status": ["ERROR"]}) + "\n"
            + json.dumps({"status": "ERROR", "error": "real failure"}) + "\n",
            encoding="utf-8",
        )
        strong, weak = imagegen._read_transcript(self.home, cid)
        self.assertEqual(strong, ["real failure"])
        self.assertEqual(weak, [])

    def test_bare_429_is_not_quota(self):
        self.assertEqual(imagegen.classify_error("429", False), "other")
        self.assertEqual(imagegen.classify_error("see line 429 of the log", False), "other")
        self.assertEqual(imagegen.classify_error("HTTP 429", False), "quota")
        self.assertEqual(imagegen.classify_error("code 429", False), "quota")
        self.assertEqual(imagegen.classify_error("status: 429", False), "quota")
        self.assertEqual(imagegen.classify_error("429 Too Many Requests", False), "quota")
        self.assertEqual(imagegen.classify_error("no capacity", False), "quota")
        self.assertEqual(imagegen.classify_error("capacity exhausted", False), "quota")

    # -- Pollinations ---------------------------------------------------

    def test_402_then_200(self):
        server = self.pollinations("402_once")
        result = self.run_cli(
            "a mug", "--provider", "pollinations", "--out", "out.jpg", "--json"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["provider"], "pollinations")
        self.assertEqual(server.state["count"], 2)
        self.assertIn("waiting", result.stderr.lower())

    def test_pollinations_ref_is_error(self):
        ref = self.tmp / "ref.jpg"
        ref.write_bytes(JPEG_BYTES)
        result = self.run_cli(
            "a mug", "--provider", "pollinations", "--ref", str(ref), "--json"
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("--ref", json.loads(result.stdout)["error"])

    # -- Sizes ----------------------------------------------------------

    def test_aspect_sizes(self):
        expected = {
            None: (768, 768),
            "1:1": (768, 768),
            "16:9": (1024, 576),
            "9:16": (576, 1024),
            "4:3": (886, 664),
            "3:4": (665, 886),
            "3:2": (940, 626),
            "2:3": (627, 940),
        }
        for aspect, size in expected.items():
            with self.subTest(aspect=aspect):
                width, height = imagegen.aspect_size(aspect)
                self.assertEqual((width, height), size)
                self.assertLessEqual(width * height, imagegen.POLLINATIONS_AREA)


if __name__ == "__main__":
    unittest.main()
