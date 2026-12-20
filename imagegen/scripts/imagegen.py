#!/usr/bin/env python3
"""Generate an image with the Antigravity CLI, falling back to Pollinations.

Standard library only.  Pillow is imported lazily and only when a format
conversion is actually requested.
"""

from __future__ import annotations

import argparse
import io
import json
import math
import os
import random
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

ASPECTS = ("1:1", "2:3", "3:2", "3:4", "4:3", "9:16", "16:9")
POLLINATIONS_AREA = 589824  # 768 * 768
DEFAULT_POLLINATIONS_BASE = "https://image.pollinations.ai"

QUOTA_RE = re.compile(
    r"image generation quota (has been )?exceeded"
    r"|individual quota reached"
    r"|quota (has been )?(exceeded|exhausted|reached)"
    r"|RESOURCE_EXHAUSTED"
    r"|MODEL_CAPACITY_EXHAUSTED"
    r"|rate limit"
    r"|too many requests"
    r"|capacity exhausted"
    r"|exhausted capacity"
    r"|no capacity"
    r"|(?:\bcode\b|\bstatus\b|HTTP)\s*[:=]?\s*429\b",
    re.IGNORECASE,
)

CID_RE = re.compile(r"^[A-Za-z0-9-]+$")
ABORTED_RE = re.compile(r"tool execution aborted", re.IGNORECASE)
WAITING_RE = re.compile(r"\bwaiting\b", re.IGNORECASE)

IMAGE_MAGIC = (
    ("jpeg", b"\xff\xd8\xff", (".jpg", ".jpeg")),
    ("png", b"\x89PNG\r\n\x1a\n", (".png",)),
    ("gif", b"GIF8", (".gif",)),
    ("webp", b"RIFF", (".webp",)),
)

FORMAT_EXT = {
    "jpeg": ".jpg",
    "png": ".png",
    "gif": ".gif",
    "webp": ".webp",
}

REQUEST_TEMPLATE = (
    'Invoke one subagent with TypeName "image-generator". Give it this task text, '
    "word for word:\n"
    "\n"
    "Call generate_image exactly once with exactly these arguments, without "
    "rewriting or extending the prompt, and without retrying:\n"
    "{args}\n"
    "Then send back the saved file path, or the error text verbatim.\n"
    "\n"
    "Wait for its reply and do not end your turn before it arrives. Then answer "
    "with only that path or error text."
)


class Failure(Exception):
    """A user-facing failure with a process exit code."""

    def __init__(self, message: str, code: int = 1, notes: list[str] | None = None,
                 provider: str | None = None, detail: str = ""):
        super().__init__(message)
        self.message = message
        self.code = code
        self.notes = notes or []
        self.provider = provider
        self.detail = detail


# ---------------------------------------------------------------------------
# image sniffing / header parsing


def sniff_format(data: bytes) -> str | None:
    for name, magic, _ in IMAGE_MAGIC:
        if name == "webp":
            if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
                return "webp"
        elif data.startswith(magic):
            return name
    return None


def image_size(data: bytes) -> tuple[int | None, int | None]:
    """Read width/height from a JPEG, PNG, GIF or WEBP header."""
    fmt = sniff_format(data)
    try:
        if fmt == "png" and len(data) >= 24:
            return (int.from_bytes(data[16:20], "big"),
                    int.from_bytes(data[20:24], "big"))
        if fmt == "gif" and len(data) >= 10:
            return (int.from_bytes(data[6:8], "little"),
                    int.from_bytes(data[8:10], "little"))
        if fmt == "jpeg":
            return _jpeg_size(data)
        if fmt == "webp":
            return _webp_size(data)
    except (IndexError, ValueError):
        pass
    return None, None


def _jpeg_size(data: bytes) -> tuple[int | None, int | None]:
    sof = set(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
    i = 2
    n = len(data)
    while i + 9 <= n:
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        if marker == 0xDA:  # start of scan; no SOF before it
            break
        if i + 4 > n:
            break
        length = int.from_bytes(data[i + 2:i + 4], "big")
        if marker in sof and i + 9 <= n:
            height = int.from_bytes(data[i + 5:i + 7], "big")
            width = int.from_bytes(data[i + 7:i + 9], "big")
            return width, height
        i += 2 + length
    return None, None


def _webp_size(data: bytes) -> tuple[int | None, int | None]:
    if len(data) < 30:
        return None, None
    chunk = data[12:16]
    if chunk == b"VP8X":
        width = 1 + int.from_bytes(data[24:27], "little")
        height = 1 + int.from_bytes(data[27:30], "little")
        return width, height
    if chunk == b"VP8 " and len(data) >= 30:
        width = int.from_bytes(data[26:28], "little") & 0x3FFF
        height = int.from_bytes(data[28:30], "little") & 0x3FFF
        return width, height
    if chunk == b"VP8L" and len(data) >= 25:
        b = data[21:25]
        width = 1 + (((b[1] & 0x3F) << 8) | b[0])
        height = 1 + (((b[3] & 0x0F) << 10) | (b[2] << 2) | ((b[1] & 0xC0) >> 6))
        return width, height
    return None, None


# ---------------------------------------------------------------------------
# output handling


def default_out_path() -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return Path.cwd() / f"imagegen_{stamp}.jpg"


def aspect_size(aspect: str | None) -> tuple[int, int]:
    """Largest aspect-correct size whose pixel area stays under the cap."""
    if not aspect:
        aspect = "1:1"
    a, b = (int(part) for part in aspect.split(":"))
    width = int(math.floor(math.sqrt(POLLINATIONS_AREA * a / b)))
    height = int(math.floor(width * b / a))
    if width < 1:
        width = 1
    if height < 1:
        height = 1
    while width * height > POLLINATIONS_AREA:
        height -= 1
    return width, height


def _convert(data: bytes, target_ext: str) -> bytes:
    from PIL import Image  # optional dependency, imported only when needed

    image = Image.open(io.BytesIO(data))
    buffer = io.BytesIO()
    if target_ext in (".jpg", ".jpeg"):
        if image.mode not in ("RGB", "L"):
            image = image.convert("RGB")
        image.save(buffer, format="JPEG", quality=95)
    elif target_ext == ".png":
        if image.mode not in ("RGB", "RGBA", "L", "LA"):
            image = image.convert("RGBA")
        image.save(buffer, format="PNG")
    elif target_ext == ".webp":
        if image.mode not in ("RGB", "RGBA"):
            image = image.convert("RGBA")
        image.save(buffer, format="WEBP")
    elif target_ext == ".gif":
        image.save(buffer, format="GIF")
    else:  # pragma: no cover - guarded by caller
        raise ValueError(f"unsupported conversion target {target_ext}")
    return buffer.getvalue()


def write_image(data: bytes, out_path: Path, force: bool) -> tuple[Path, list[str]]:
    """Write the bytes, converting or renaming as required.

    Returns the final path and any notes (e.g. missing Pillow).
    """
    notes: list[str] = []
    fmt = sniff_format(data)
    if fmt is None:
        raise Failure("the provider returned data that is not a recognisable image")

    ext = out_path.suffix.lower()
    if ext in (".jpeg", ".jpg"):
        ext = ".jpg"
    real_ext = FORMAT_EXT[fmt]

    if ext and ext not in FORMAT_EXT.values():
        notes.append(f"unsupported output extension {out_path.suffix}; saved as {real_ext}")
        out_path = out_path.with_suffix(real_ext)
        ext = real_ext

    payload = data
    if ext and ext != real_ext:
        try:
            payload = _convert(data, ext)
        except ImportError:
            notes.append(
                f"Pillow is not installed; saved as {real_ext} instead of {out_path.suffix}"
            )
            out_path = out_path.with_suffix(real_ext)
        except Exception as exc:  # Pillow present but conversion failed
            raise Failure(f"could not convert image to {out_path.suffix}: {exc}") from exc

    final = out_path
    temp_path: Path | None = None
    try:
        final.parent.mkdir(parents=True, exist_ok=True)
        if force:
            fd, temp_name = tempfile.mkstemp(
                prefix=f".{final.stem[:40]}.",
                suffix=".tmp",
                dir=str(final.parent),
            )
            temp_path = Path(temp_name)
            with os.fdopen(fd, "wb") as handle:
                handle.write(payload)
            delay = 0.01
            for attempt in range(10):
                try:
                    os.replace(temp_path, final)
                    temp_path = None
                    break
                except PermissionError:
                    if attempt == 9:
                        raise
                    time.sleep(delay)
                    delay = min(delay * 2, 0.25)
        else:
            counter = 2
            while True:
                if final.exists():
                    final = out_path.with_name(
                        f"{out_path.stem}-{counter}{out_path.suffix}"
                    )
                    counter += 1
                    continue
                try:
                    with final.open("xb") as handle:
                        handle.write(payload)
                    break
                except FileExistsError:
                    final = out_path.with_name(
                        f"{out_path.stem}-{counter}{out_path.suffix}"
                    )
                    counter += 1
    except OSError as exc:
        raise Failure(f"could not write {final}: {exc}") from exc
    finally:
        if temp_path is not None:
            try:
                temp_path.unlink()
            except OSError:
                pass
    return final, notes


# ---------------------------------------------------------------------------
# Antigravity


def agy_binary() -> list[str] | None:
    explicit = os.environ.get("IMAGEGEN_AGY_BIN")
    if explicit:
        path = Path(explicit)
        if not path.is_file():
            return None
        if path.suffix.lower() == ".py":
            return [sys.executable, str(path)]
        return [str(path)]
    found = shutil.which("agy")
    if not found:
        return None
    return [found]


def agy_home() -> Path:
    return Path(os.environ.get("IMAGEGEN_AGY_HOME") or Path.home() / ".gemini" / "antigravity-cli")


def agy_model(binary: list[str], timeout: float = 60.0) -> str | None:
    explicit = os.environ.get("IMAGEGEN_AGY_MODEL")
    if explicit:
        return explicit
    try:
        proc = subprocess.run(
            binary + ["models"],
            capture_output=True,
            timeout=min(60.0, timeout),
            encoding="utf-8",
            errors="replace",
        )
    except (OSError, subprocess.SubprocessError):
        return None
    for line in (proc.stdout or "").splitlines():
        fields = line.split()
        if fields and fields[0].endswith("-low"):
            return fields[0]
    return None


def _valid_cid(value) -> bool:
    return isinstance(value, str) and bool(CID_RE.fullmatch(value))


def _parse_stream(stdout: str) -> tuple[str | None, str | None, dict]:
    cid = None
    subcid = None
    result: dict = {}
    for line in stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        if event.get("event") == "init" and not cid:
            candidate = event.get("conversation_id")
            if _valid_cid(candidate):
                cid = candidate
        update = event.get("step_update")
        if isinstance(update, dict):
            info = update.get("subagent_info")
            if isinstance(info, dict):
                subs = info.get("subagents")
                if isinstance(subs, list):
                    for sub in subs:
                        if isinstance(sub, dict) and _valid_cid(sub.get("conversation_id")):
                            subcid = sub["conversation_id"]
        if event.get("event") == "result":
            raw = event.get("result")
            if isinstance(raw, dict):
                result = raw
    return cid, subcid, result


def _read_transcript(home: Path, conversation_id: str | None,
                     include_generic: bool = False) -> tuple[list[str], list[str]]:
    """Return (strong, weak) error texts from one conversation transcript."""
    strong: list[str] = []
    weak: list[str] = []
    if not conversation_id:
        return strong, weak
    path = (home / "brain" / conversation_id / ".system_generated" / "logs"
            / "transcript_full.jsonl")
    if not path.is_file():
        return strong, weak
    try:
        with path.open(encoding="utf-8", errors="replace") as handle:
            for line in handle:
                try:
                    step = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(step, dict):
                    continue
                status = str(step.get("status") or "").upper()
                if status == "ERROR":
                    if step.get("error"):
                        strong.append(str(step["error"]))
                    if step.get("content"):
                        strong.append(str(step["content"]))
                elif include_generic and step.get("type") == "GENERIC" and step.get("content"):
                    weak.append(str(step["content"]))
    except OSError:
        return strong, weak
    return strong, weak


def _prompt_variants(prompt: str) -> list[str]:
    variants = {
        prompt,
        json.dumps(prompt, ensure_ascii=False),
        json.dumps(prompt),
        json.dumps(prompt, ensure_ascii=False)[1:-1],
        json.dumps(prompt)[1:-1],
        prompt.replace("\n", "\\n"),
        prompt.replace("\r\n", "\\n").replace("\r", "\\n"),
    }
    return sorted((v for v in variants if v), key=len, reverse=True)


def _prompt_spans(text: str, prompt: str) -> list[tuple[int, int]]:
    """Spans of ``text`` occupied by echoes of the prompt and its variants."""
    spans: list[tuple[int, int]] = []
    for variant in _prompt_variants(prompt):
        start = 0
        while True:
            index = text.find(variant, start)
            if index < 0:
                break
            spans.append((index, index + len(variant)))
            start = index + 1
    spans.sort()
    merged: list[tuple[int, int]] = []
    for start, end in spans:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _inside_span(start: int, end: int, spans: list[tuple[int, int]]) -> bool:
    return any(start >= span_start and end <= span_end
               for span_start, span_end in spans)


def _match_outside_prompt(pattern: re.Pattern, text: str,
                          prompt: str) -> re.Match | None:
    """First pattern match that is not wholly inside a prompt echo."""
    spans = _prompt_spans(text, prompt)
    for match in pattern.finditer(text):
        if not _inside_span(match.start(), match.end(), spans):
            return match
    return None


def _clip(text: str, limit: int = 300) -> str:
    text = " ".join(text.split())
    return text[:limit]


def classify_error(text: str, timed_out: bool, prompt: str = "") -> str:
    if _match_outside_prompt(QUOTA_RE, text, prompt):
        return "quota"
    if timed_out or _match_outside_prompt(ABORTED_RE, text, prompt):
        return "aborted"
    if not text.strip():
        return "aborted"
    return "other"


def _kill_process_tree(proc: subprocess.Popen) -> None:
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                capture_output=True,
                timeout=30,
            )
        except (OSError, subprocess.SubprocessError):
            pass
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            try:
                proc.kill()
            except OSError:
                pass
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass


def _attempt_antigravity(
    binary: list[str],
    home: Path,
    model: str | None,
    prompt: str,
    aspect: str | None,
    refs: list[Path],
    timeout: float,
) -> dict:
    image_name = "img_" + secrets.token_hex(4)
    tool_args: dict = {"Prompt": prompt, "ImageName": image_name}
    if aspect:
        tool_args["AspectRatio"] = aspect
    if refs:
        tool_args["ImagePaths"] = [str(path) for path in refs]
    args_json = json.dumps(tool_args, ensure_ascii=False)
    request = REQUEST_TEMPLATE.format(args=args_json)

    command = list(binary)
    if model:
        command += ["--model", model, "--effort", "low"]
    command += [
        "--disable-slash-commands",
        "--settings",
        '{"permissions":{"deny":["write_file(*)","command(*)"]}}',
        "--output-format",
        "stream-json",
    ]
    for directory in dict.fromkeys(str(path.parent) for path in refs):
        command += ["--add-dir", directory]

    cwd = tempfile.mkdtemp(prefix="imagegen-agy-")
    logdir = Path(tempfile.mkdtemp(prefix="imagegen-log-"))
    request_path = logdir / "request.txt"
    stdout_path = logdir / "stdout.jsonl"
    stderr_path = logdir / "stderr.txt"
    timed_out = False
    stdout = ""
    stderr = ""
    result: dict = {}
    cid = None
    subcid = None
    try:
        request_path.write_text(request, encoding="utf-8")
        with request_path.open("rb") as stdin_handle, \
                stdout_path.open("w", encoding="utf-8") as out_handle, \
                stderr_path.open("w", encoding="utf-8") as err_handle:
            try:
                proc = subprocess.Popen(
                    command,
                    stdin=stdin_handle,
                    stdout=out_handle,
                    stderr=err_handle,
                    cwd=cwd,
                    **({} if os.name == "nt" else {"start_new_session": True}),
                )
            except OSError as exc:
                return {"error": f"could not start antigravity: {exc}", "timed_out": False,
                        "image": None, "prompt": prompt, "cid": None, "subcid": None}
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
                _kill_process_tree(proc)
        stdout = stdout_path.read_text(encoding="utf-8", errors="replace")
        stderr = stderr_path.read_text(encoding="utf-8", errors="replace")
    finally:
        shutil.rmtree(cwd, ignore_errors=True)
        shutil.rmtree(logdir, ignore_errors=True)

    cid, subcid, result = _parse_stream(stdout)

    image_path = None
    if cid:
        brain = home / "brain" / cid
        if brain.is_dir():
            candidates = [
                p for p in brain.glob(f"{image_name}_*")
                if p.is_file() and p.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp", ".gif")
            ]
            if candidates:
                image_path = max(candidates, key=lambda p: p.stat().st_mtime)

    return {
        "image": image_path,
        "result": result,
        "cid": cid,
        "subcid": subcid,
        "stderr": stderr,
        "timed_out": timed_out,
        "prompt": prompt,
    }


def run_antigravity(prompt, aspect, refs, timeout) -> bytes:
    binary = agy_binary()
    if not binary:
        raise Failure(
            "Antigravity CLI (agy) was not found; use --provider pollinations to "
            "generate with Pollinations instead"
        )
    home = agy_home()
    model = agy_model(binary, timeout)

    last_error = ""
    for attempt in (1, 2):
        outcome = _attempt_antigravity(binary, home, model, prompt, aspect, refs, timeout)
        if outcome["image"]:
            return Path(outcome["image"]).read_bytes()

        strong: list[str] = []
        weak: list[str] = []
        for conversation_id, include_generic in (
            (outcome.get("cid"), False),
            (outcome.get("subcid"), True),
        ):
            found_strong, found_weak = _read_transcript(home, conversation_id, include_generic)
            strong += found_strong
            weak += found_weak
        result = outcome.get("result") or {}
        if result.get("error"):
            strong.append(str(result["error"]))
        if result.get("response"):
            weak.append(str(result["response"]))
        if outcome.get("stderr"):
            weak.append(outcome["stderr"])
        if outcome.get("error"):
            strong.append(outcome["error"])

        strong_raw = "\n".join(strong)
        weak_raw = "\n".join(weak)
        haystack = strong_raw if strong_raw.strip() else weak_raw
        kind = classify_error(haystack, bool(outcome.get("timed_out")), prompt)
        if (kind == "other" and not strong_raw.strip()
                and str(result.get("status") or "").upper() == "SUCCESS"
                and _match_outside_prompt(WAITING_RE, weak_raw, prompt)):
            kind = "aborted"
        last_error = haystack.strip()

        if kind == "aborted" and attempt == 1:
            continue
        if kind == "quota":
            detail = _clip(last_error)
            raise Failure(
                "Antigravity image generation quota is exhausted"
                + (f": {detail}" if detail else ""),
                code=3,
                provider="antigravity",
                detail=detail,
            )
        if kind == "aborted":
            raise Failure(
                "Antigravity image generation was aborted: "
                + (last_error or "no error text and no image was produced"),
                provider="antigravity",
            )
        raise Failure(
            "Antigravity image generation failed: " + (last_error or "no image was produced")
            + "\n--provider pollinations can be used manually.",
            provider="antigravity",
        )
    raise Failure("Antigravity image generation failed", provider="antigravity")


# ---------------------------------------------------------------------------
# Pollinations


def pollinations_base() -> str:
    return (os.environ.get("IMAGEGEN_POLLINATIONS_BASE") or DEFAULT_POLLINATIONS_BASE).rstrip("/")


def _retry_after(headers, default: float = 45.0) -> float:
    raw = headers.get("Retry-After") if headers else None
    if not raw:
        return default
    raw = str(raw).strip()
    try:
        seconds = float(raw)
    except (TypeError, ValueError):
        seconds = None
    if seconds is not None:
        if not math.isfinite(seconds):
            return default
        return max(0.0, seconds)
    try:
        when = parsedate_to_datetime(raw)
    except (TypeError, ValueError, IndexError):
        return default
    if when is None:
        return default
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    try:
        seconds = (when - datetime.now(timezone.utc)).total_seconds()
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(seconds):
        return default
    return max(0.0, seconds)


def run_pollinations(prompt: str, aspect: str | None, seed: int | None) -> tuple[bytes, list[str]]:
    width, height = aspect_size(aspect)
    if seed is None:
        seed = random.randrange(0, 2 ** 31)
    url = (
        f"{pollinations_base()}/prompt/{urllib.parse.quote(prompt, safe='')}"
        f"?width={width}&height={height}&seed={seed}&nologo=true"
    )
    request = urllib.request.Request(url, headers={"User-Agent": "imagegen-skill/1.0"})

    notes = [
        "Pollinations uses a much weaker model, adds a Pollinations logo, "
        "and caches results publicly."
    ]
    attempts = 0
    server_retried = False
    last_error = "Pollinations did not return an image"
    while attempts < 3:
        attempts += 1
        try:
            with urllib.request.urlopen(request, timeout=180) as response:
                payload = response.read()
            if sniff_format(payload) is None:
                last_error = "Pollinations returned data that is not an image"
                continue
            return payload, notes
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", errors="replace")[:500]
            except Exception:
                pass
            last_error = f"Pollinations HTTP {exc.code}: {body}".strip()
            if exc.code in (402, 429):
                if attempts >= 3:
                    break
                wait = min(90.0, _retry_after(exc.headers) + 1.0)
                print(
                    f"waiting {wait:.0f}s for the Pollinations free limit",
                    file=sys.stderr,
                )
                time.sleep(wait)
                continue
            if 500 <= exc.code < 600 and not server_retried:
                server_retried = True
                continue
            break
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_error = f"Pollinations request failed: {exc}"
            if not server_retried:
                server_retried = True
                continue
            break
    raise Failure(last_error, provider="pollinations")


# ---------------------------------------------------------------------------
# CLI


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Generate an image with Antigravity, falling back to Pollinations."
    )
    parser.add_argument("prompt", nargs="?", help="image prompt")
    parser.add_argument("--prompt-file", metavar="PATH",
                        help='read the prompt from a UTF-8 file, or "-" for stdin')
    parser.add_argument("--out", metavar="PATH", help="output file")
    parser.add_argument("--aspect", choices=ASPECTS, help="aspect ratio")
    parser.add_argument("--ref", action="append", default=[], metavar="PATH",
                        help="reference image (repeatable)")
    parser.add_argument("--provider", choices=("auto", "antigravity", "pollinations"),
                        default="auto")
    parser.add_argument("--seed", type=int, help="Pollinations seed")
    parser.add_argument("--timeout", type=float, default=400.0,
                        help="seconds per Antigravity attempt (default 400)")
    parser.add_argument("--force", action="store_true", help="overwrite an existing output")
    parser.add_argument("--json", action="store_true", help="print one JSON object")
    return parser


def read_prompt(args, parser: argparse.ArgumentParser) -> str:
    if args.prompt is not None and args.prompt_file is not None:
        parser.error("give either a prompt argument or --prompt-file, not both")
    if args.prompt is None and args.prompt_file is None:
        parser.error("a prompt argument or --prompt-file is required")
    if args.prompt is not None:
        prompt = args.prompt
    else:
        try:
            if args.prompt_file == "-":
                prompt = sys.stdin.buffer.read().decode("utf-8-sig")
            else:
                prompt = Path(args.prompt_file).read_text(encoding="utf-8-sig")
        except UnicodeDecodeError as exc:
            raise Failure(f"the prompt must be UTF-8: {exc}") from exc
        except OSError as exc:
            raise Failure(f"could not read prompt file: {exc}") from exc
    if not prompt.strip():
        raise Failure("the prompt is empty")
    return prompt


def emit_success(path: Path, provider: str, data: bytes, notes: list[str], as_json: bool) -> None:
    width, height = image_size(data)
    if as_json:
        print(json.dumps({
            "ok": True,
            "path": str(path),
            "provider": provider,
            "width": width,
            "height": height,
            "notes": notes,
            "error": None,
        }))
        return
    print(f"saved: {path}")
    print(f"provider: {provider}")
    if width and height:
        print(f"size: {width}x{height}")
    for note in notes:
        print(f"note: {note}")


def emit_failure(failure: Failure, as_json: bool) -> None:
    if as_json:
        print(json.dumps({
            "ok": False,
            "path": None,
            "provider": failure.provider,
            "width": None,
            "height": None,
            "notes": failure.notes,
            "error": failure.message,
        }))
    else:
        print(f"error: {failure.message}", file=sys.stderr)
        for note in failure.notes:
            print(f"note: {note}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if not math.isfinite(args.timeout) or args.timeout <= 0:
            raise Failure("--timeout must be a finite number greater than 0")

        prompt = read_prompt(args, parser)

        out_path = (Path(os.path.abspath(os.path.expanduser(args.out)))
                    if args.out else default_out_path())
        try:
            if out_path.exists() and out_path.is_dir():
                raise Failure(f"output path is a directory: {out_path}")
        except OSError as exc:
            raise Failure(f"cannot use output path {out_path}: {exc}") from exc

        refs: list[Path] = []
        for ref in args.ref:
            path = Path(os.path.abspath(os.path.expanduser(ref)))
            if not path.is_file():
                raise Failure(f"reference image does not exist: {ref}")
            refs.append(path)

        if args.provider == "pollinations":
            if refs:
                raise Failure(
                    "--ref is not supported with --provider pollinations "
                    "(keyless Pollinations is text-to-image only)"
                )
            data, notes = run_pollinations(prompt, args.aspect, args.seed)
            final, save_notes = write_image(data, out_path, args.force)
            notes += save_notes
            emit_success(final, "pollinations", data, notes, args.json)
            return 0

        if args.provider == "antigravity":
            try:
                data = run_antigravity(prompt, args.aspect, refs, args.timeout)
            except Failure as failure:
                failure.provider = failure.provider or "antigravity"
                if failure.code == 3:
                    failure.message += (
                        "; --provider antigravity never falls back, and "
                        "--provider pollinations can be used manually"
                    )
                raise
            final, notes = write_image(data, out_path, args.force)
            emit_success(final, "antigravity", data, notes, args.json)
            return 0

        # auto
        try:
            data = run_antigravity(prompt, args.aspect, refs, args.timeout)
        except Failure as failure:
            if failure.code != 3:
                raise
            if refs:
                detail = f": {failure.detail}" if failure.detail else ""
                raise Failure(
                    "Antigravity image generation quota is exhausted" + detail
                    + ". No fallback: Pollinations is text-to-image only and "
                    "reference images were given. Retry later, or run without "
                    "--ref using --provider pollinations.",
                    code=3,
                    provider="antigravity",
                ) from failure
            fallback_note = "Antigravity image generation quota is exhausted"
            if failure.detail:
                fallback_note += f": {failure.detail}"
            fallback_note += "; used Pollinations instead."
            data, notes = run_pollinations(prompt, args.aspect, args.seed)
            notes.insert(0, fallback_note)
            final, save_notes = write_image(data, out_path, args.force)
            notes += save_notes
            emit_success(final, "pollinations", data, notes, args.json)
            return 0

        final, notes = write_image(data, out_path, args.force)
        emit_success(final, "antigravity", data, notes, args.json)
        return 0

    except Failure as failure:
        emit_failure(failure, args.json)
        return failure.code


if __name__ == "__main__":
    sys.exit(main())
