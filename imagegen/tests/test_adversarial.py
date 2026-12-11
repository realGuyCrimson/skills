"""Adversarial input and partial-failure tests for scripts/imagegen.py."""

from __future__ import annotations

import base64
import concurrent.futures
import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "imagegen.py"
sys.path.insert(0, str(ROOT / "scripts"))

import imagegen  # noqa: E402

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
import subprocess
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
        delay = float(os.environ.get("FAKE_AGY_MODELS_SLEEP", "0"))
        if delay > 0:
            time.sleep(delay)
        print("fake-image-low\tFake Image (Low)")
        return 0

    raw = sys.stdin.buffer.read().decode("utf-8")
    append(scenario / "stdin.txt", raw + "\n===ATTEMPT===\n")

    counter = scenario / "attempts.txt"
    try:  # concurrent runs share this file and may see it half-written
        attempts = int(counter.read_text() or 0) if counter.exists() else 0
        attempts += 1
        counter.write_text(str(attempts))
    except (OSError, ValueError):
        attempts = 1

    mode = os.environ.get("FAKE_AGY_MODE", "success")
    if mode == "aborted_then_quota":
        mode = "aborted" if attempts == 1 else "quota"
    elif mode == "grandchild_sleep":
        subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        time.sleep(30)
    elif mode == "sleep":
        time.sleep(float(os.environ.get("FAKE_AGY_SLEEP", "30")))

    lines = raw.splitlines()
    index = next(
        i for i, line in enumerate(lines)
        if line.startswith("Call generate_image exactly once")
    )
    args = json.loads(lines[index + 1])
    image_name = args["ImageName"]

    home = Path(os.environ["IMAGEGEN_AGY_HOME"])
    cid = "main-" + secrets.token_hex(6)
    subcid = "sub-" + secrets.token_hex(6)
    sys.stdout.reconfigure(encoding="utf-8")

    if mode == "success":
        brain = home / "brain" / cid
        brain.mkdir(parents=True, exist_ok=True)
        (brain / f"{image_name}_{int(time.time() * 1000)}.jpg").write_bytes(JPEG)
    elif mode == "corrupt_image":
        brain = home / "brain" / cid
        brain.mkdir(parents=True, exist_ok=True)
        (brain / f"{image_name}_{int(time.time() * 1000)}.jpg").write_bytes(b"")

    error = None
    if mode == "quota":
        error = "image generation quota exceeded for this account"
    elif mode == "aborted":
        error = "tool execution aborted"
    elif mode == "other":
        error = "the model refused this request for safety reasons"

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
    print(json.dumps({
        "event": "result",
        "result": {
            "conversation_id": cid,
            "status": "SUCCESS",
            "response": error or "Completed successfully.",
            "error": error,
        },
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''.replace("__JPEG__", repr(JPEG_BYTES))


class FakePollinations:
    """Local HTTP server simulating Pollinations responses and headers."""

    def __init__(self, responses):
        state = {"responses": list(responses), "count": 0, "paths": []}

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                idx = state["count"]
                state["count"] += 1
                state["paths"].append(self.path)
                spec = state["responses"][min(idx, len(state["responses"]) - 1)]
                status, headers, body = spec
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v)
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


class AdversarialImageGenTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="imagegen-adv-"))
        self.work = self.tmp / "work"
        self.work.mkdir()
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
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_cli(self, *args, env=None, cwd=None, stdin_data=None, timeout=60):
        merged = self.env.copy()
        if env:
            merged.update(env)
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            cwd=cwd or self.work,
            env=merged,
            input=stdin_data.encode("utf-8") if stdin_data is not None else None,
            capture_output=True,
            timeout=timeout,
        )
        proc.stdout = proc.stdout.decode("utf-8", errors="replace")
        proc.stderr = proc.stderr.decode("utf-8", errors="replace")
        return proc

    def pollinations(self, responses) -> FakePollinations:
        server = FakePollinations(responses)
        self.servers.append(server)
        self.env["IMAGEGEN_POLLINATIONS_BASE"] = server.base
        return server

    def attempts(self) -> int:
        path = self.scenario / "attempts.txt"
        return int(path.read_text()) if path.exists() else 0

    # -- Confirmed defects ----------------------------------------------

    def test_short_prompt_quota_falls_back_in_auto_mode(self):
        for prompt in ("a", "quota"):
            with self.subTest(prompt=prompt):
                srv = self.pollinations([(200, {"Content-Type": "image/jpeg"}, JPEG_BYTES)])
                result = self.run_cli(
                    prompt, "--out", f"out_{prompt}.jpg", "--json",
                    env={"FAKE_AGY_MODE": "quota"},
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                payload = json.loads(result.stdout)
                self.assertTrue(payload["ok"])
                self.assertEqual(payload["provider"], "pollinations")
                self.assertEqual(srv.state["count"], 1)

    def test_short_prompt_aborted_still_retries_once(self):
        result = self.run_cli(
            "a", "--provider", "antigravity", "--out", "out.jpg", "--json",
            env={"FAKE_AGY_MODE": "aborted"},
        )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.attempts(), 2)

    def test_timeout_nan_and_inf_fail_cleanly_without_traceback(self):
        for val in ("nan", "inf"):
            with self.subTest(timeout=val):
                result = self.run_cli(
                    "a mug", "--provider", "antigravity", "--timeout", val,
                    "--out", "out.jpg", "--json",
                )
                self.assertEqual(result.returncode, 1)
                self.assertNotIn("Traceback", result.stderr)
                payload = json.loads(result.stdout)
                self.assertFalse(payload["ok"])

    def test_out_drive_root_no_force_fails_cleanly_without_traceback(self):
        anchor = self.tmp.anchor
        result = self.run_cli(
            "a mug", "--provider", "antigravity", "--out", anchor, "--json",
        )
        self.assertEqual(result.returncode, 1)
        self.assertNotIn("Traceback", result.stderr)
        payload = json.loads(result.stdout)
        self.assertFalse(payload["ok"])

    def test_out_existing_directory_without_force_fails_cleanly(self):
        existing = self.work / "existing_dir"
        existing.mkdir()
        for out_arg in (str(existing), ".", ".."):
            with self.subTest(out=out_arg):
                result = self.run_cli(
                    "a mug", "--provider", "antigravity", "--out", out_arg, "--json",
                )
                self.assertEqual(result.returncode, 1, result.stdout)
                payload = json.loads(result.stdout)
                self.assertFalse(payload["ok"])
        self.assertFalse((self.tmp / "work-2").exists())
        self.assertFalse((self.work / "existing_dir-2").exists())
        self.assertFalse((self.work / "..-2").exists())

    def test_concurrent_force_writes_do_not_corrupt_output(self):
        big_a = JPEG_BYTES + b"A" * 200_000
        big_b = JPEG_BYTES + b"B" * 500_000
        target = self.work / "race_force.jpg"
        errors = []

        for _ in range(15):
            barrier = threading.Barrier(4)

            def writer(idx):
                barrier.wait()
                try:
                    imagegen.write_image(big_a if idx % 2 == 0 else big_b, target, force=True)
                except Exception as exc:
                    errors.append(f"{type(exc).__name__}: {exc}")

            threads = [threading.Thread(target=writer, args=(i,)) for i in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(errors, [])
            content = target.read_bytes()
            self.assertTrue(
                content == big_a or content == big_b,
                f"corrupted file len={len(content)}",
            )

    def test_agy_models_hang_respects_timeout(self):
        started = time.monotonic()
        result = self.run_cli(
            "a mug", "--provider", "antigravity", "--timeout", "1",
            "--out", "out.jpg", "--json",
            env={"FAKE_AGY_MODELS_SLEEP": "4"},
            timeout=20,
        )
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 2.5, f"hung {elapsed:.2f}s ignoring --timeout 1; rc={result.returncode}")

    def test_retry_after_http_date_and_nan(self):
        srv = self.pollinations([
            (429, {"Retry-After": "Wed, 21 Oct 2015 07:28:00 GMT"}, b"limit"),
            (200, {"Content-Type": "image/jpeg"}, JPEG_BYTES),
            (429, {"Retry-After": "nan"}, b"limit"),
            (200, {"Content-Type": "image/jpeg"}, JPEG_BYTES),
        ])
        with unittest.mock.patch.dict(os.environ, {"IMAGEGEN_POLLINATIONS_BASE": srv.base}):
            with self.subTest(header="http-date"):
                sleeps_date: list[float] = []
                with unittest.mock.patch.object(imagegen.time, "sleep", side_effect=sleeps_date.append):
                    imagegen.run_pollinations("a mug", "1:1", 1)
                self.assertLessEqual(sleeps_date[0], 5.0)

            with self.subTest(header="nan"):
                sleeps_nan: list[float] = []
                with unittest.mock.patch.object(imagegen.time, "sleep", side_effect=sleeps_nan.append):
                    imagegen.run_pollinations("a mug", "1:1", 1)
                self.assertEqual(sleeps_nan[0], 46.0)

    # -- Adversarial inputs & partial failures that hold up -------------

    def test_odd_prompts_reach_antigravity_and_pollinations(self):
        prompt = 'Say "100% & 50%" + \'hi\' #1 ?a=b/c %PATH% %s\ncafé 日本語 ☕'
        srv = self.pollinations([(200, {"Content-Type": "image/jpeg"}, JPEG_BYTES)])

        pfile = self.work / "prompt.txt"
        pfile.write_text(prompt, encoding="utf-8")

        for label, args, stdin_data in (
            ("cli", [prompt], None),
            ("file", ["--prompt-file", str(pfile)], None),
            ("stdin", ["--prompt-file", "-"], "\ufeff" + prompt),
        ):
            with self.subTest(source=label):
                r_agy = self.run_cli(
                    *args, "--provider", "antigravity", "--out", f"agy_{label}.jpg", "--json",
                    stdin_data=stdin_data,
                )
                self.assertEqual(r_agy.returncode, 0, r_agy.stderr)
                sent = (self.scenario / "stdin.txt").read_text(encoding="utf-8")
                self.assertIn(json.dumps(prompt, ensure_ascii=False), sent)

                r_pol = self.run_cli(
                    *args, "--provider", "pollinations", "--out", f"pol_{label}.jpg", "--json",
                    stdin_data=stdin_data,
                )
                self.assertEqual(r_pol.returncode, 0, r_pol.stderr)
                parsed = urllib.parse.urlparse(srv.state["paths"][-1])
                decoded = urllib.parse.unquote(parsed.path.removeprefix("/prompt/"))
                self.assertEqual(decoded, prompt)

    def test_very_long_prompt_via_prompt_file(self):
        srv = self.pollinations([(200, {"Content-Type": "image/jpeg"}, JPEG_BYTES)])
        p_25k = self.work / "long25k.txt"
        p_25k.write_text("word " * 5000, encoding="utf-8")

        r_agy = self.run_cli(
            "--prompt-file", str(p_25k), "--provider", "antigravity", "--out", "long_agy.jpg", "--json"
        )
        self.assertEqual(r_agy.returncode, 0, r_agy.stderr)

        r_pol = self.run_cli(
            "--prompt-file", str(p_25k), "--provider", "pollinations", "--out", "long_pol.jpg", "--json"
        )
        self.assertEqual(r_pol.returncode, 0, r_pol.stderr)
        self.assertEqual(srv.state["count"], 1)

        p_100k = self.work / "long100k.txt"
        p_100k.write_text("word " * 20000, encoding="utf-8")
        r_huge = self.run_cli(
            "--prompt-file", str(p_100k), "--provider", "pollinations", "--out", "huge.jpg", "--json"
        )
        self.assertEqual(r_huge.returncode, 1)
        self.assertNotIn("Traceback", r_huge.stderr)
        self.assertFalse(json.loads(r_huge.stdout)["ok"])

    def test_odd_paths_drive_relative_and_no_extension(self):
        odd_dir = self.work / "dir with spaces & 'quotes' %20 %PATH% 日本語"
        odd_dir.mkdir()
        odd_fake = odd_dir / "fake & 'agy' %s ☕.py"
        odd_fake.write_text(FAKE_AGY, encoding="utf-8")
        odd_home = odd_dir / "home & %20 ☕"
        ref = odd_dir / "ref & 'q' %s ☕.jpg"
        ref.write_bytes(JPEG_BYTES)
        out = odd_dir / "out & 'q' %s ☕.jpg"

        r_odd = self.run_cli(
            "a mug", "--ref", str(ref), "--out", str(out),
            "--provider", "antigravity", "--json",
            env={"IMAGEGEN_AGY_BIN": str(odd_fake), "IMAGEGEN_AGY_HOME": str(odd_home)},
        )
        self.assertEqual(r_odd.returncode, 0, r_odd.stderr)
        self.assertTrue(Path(json.loads(r_odd.stdout)["path"]).is_file())

        # No extension + collision increment
        r_noext1 = self.run_cli("a mug", "--provider", "antigravity", "--out", "plain_out", "--json")
        r_noext2 = self.run_cli("a mug", "--provider", "antigravity", "--out", "plain_out", "--json")
        self.assertEqual(r_noext1.returncode, 0, r_noext1.stderr)
        self.assertEqual(r_noext2.returncode, 0, r_noext2.stderr)
        self.assertEqual(Path(json.loads(r_noext1.stdout)["path"]), self.work / "plain_out")
        self.assertEqual(Path(json.loads(r_noext2.stdout)["path"]), self.work / "plain_out-2")

        # Windows drive-relative path
        if os.name == "nt":
            drive = self.work.drive
            if drive:
                (self.work / "drv_ref.jpg").write_bytes(JPEG_BYTES)
                r_drv = self.run_cli(
                    "a mug", "--ref", f"{drive}drv_ref.jpg", "--out", f"{drive}drv_out.jpg",
                    "--provider", "antigravity", "--json",
                )
                self.assertEqual(r_drv.returncode, 0, r_drv.stderr)
                self.assertEqual(Path(json.loads(r_drv.stdout)["path"]), self.work / "drv_out.jpg")

        # Overlong single filename segment fails cleanly without traceback
        r_long_name = self.run_cli(
            "a mug", "--provider", "antigravity", "--out", ("x" * 260) + ".jpg", "--json"
        )
        self.assertEqual(r_long_name.returncode, 1)
        self.assertNotIn("Traceback", r_long_name.stderr)
        self.assertFalse(json.loads(r_long_name.stdout)["ok"])

    def test_concurrent_runs_same_out_no_force_preserve_all(self):
        out = self.work / "shared.jpg"
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            futs = [
                pool.submit(
                    self.run_cli, "a mug", "--provider", "antigravity",
                    "--out", str(out), "--json",
                )
                for _ in range(6)
            ]
            results = [f.result() for f in futs]

        paths = []
        for res in results:
            self.assertEqual(res.returncode, 0, (res.stdout, res.stderr))
            payload = json.loads(res.stdout)
            p = Path(payload["path"])
            self.assertTrue(p.is_file())
            self.assertEqual(p.read_bytes(), JPEG_BYTES)
            paths.append(p)
        self.assertEqual(len(set(paths)), 6)

    def test_partial_failures_and_provider_choice(self):
        # Grandchild process killed cleanly on timeout
        started = time.monotonic()
        r_gc = self.run_cli(
            "a mug", "--provider", "antigravity", "--timeout", "1",
            "--out", "gc.jpg", "--json",
            env={"FAKE_AGY_MODE": "grandchild_sleep"},
            timeout=30,
        )
        self.assertEqual(r_gc.returncode, 1)
        self.assertLess(time.monotonic() - started, 15.0)

        # Corrupt 0-byte image fails cleanly
        r_corrupt = self.run_cli(
            "a mug", "--provider", "antigravity", "--out", "corrupt.jpg", "--json",
            env={"FAKE_AGY_MODE": "corrupt_image"},
        )
        self.assertEqual(r_corrupt.returncode, 1)
        self.assertNotIn("Traceback", r_corrupt.stderr)
        self.assertFalse(json.loads(r_corrupt.stdout)["ok"])

        # Missing agy binary in auto mode does not fall back to Pollinations
        srv = self.pollinations([(200, {"Content-Type": "image/jpeg"}, JPEG_BYTES)])
        r_missing = self.run_cli(
            "a mug", "--out", "missing.jpg", "--json",
            env={"IMAGEGEN_AGY_BIN": str(self.tmp / "does_not_exist.py")},
        )
        self.assertEqual(r_missing.returncode, 1)
        self.assertEqual(srv.state["count"], 0)

        # Attempt 1 aborted, attempt 2 quota -> falls back to Pollinations
        r_a2q = self.run_cli(
            "a mug", "--out", "a2q.jpg", "--json",
            env={"FAKE_AGY_MODE": "aborted_then_quota"},
        )
        self.assertEqual(r_a2q.returncode, 0, r_a2q.stderr)
        self.assertEqual(json.loads(r_a2q.stdout)["provider"], "pollinations")
        self.assertEqual(srv.state["count"], 1)

        # Non-numeric garbage Retry-After falls back to default delay without traceback
        srv2 = self.pollinations([
            (429, {"Retry-After": "soon"}, b"limit"),
            (200, {"Content-Type": "image/jpeg"}, JPEG_BYTES),
        ])
        with unittest.mock.patch.dict(os.environ, {"IMAGEGEN_POLLINATIONS_BASE": srv2.base}):
            sleeps: list[float] = []
            with unittest.mock.patch.object(imagegen.time, "sleep", side_effect=sleeps.append):
                data, _ = imagegen.run_pollinations("a mug", "1:1", 1)
            self.assertEqual(data, JPEG_BYTES)
            self.assertEqual(sleeps, [46.0])


if __name__ == "__main__":
    unittest.main()
