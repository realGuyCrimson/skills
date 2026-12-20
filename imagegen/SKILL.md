---
name: imagegen
disable-model-invocation: true
description: Generate or edit images with Antigravity's image generator (Nano Banana), with a free Pollinations fallback when its quota runs out, and a researched image prompting guide. Use when the user wants a picture made or changed (photo, illustration, poster, logo, icon, thumbnail, banner, mockup, infographic) or wants help writing an image prompt. Charts plotted from data and SVG drawn in code belong elsewhere.
---

# Imagegen

If a path below still starts with `$`, use the folder that holds this SKILL.md.

```bash
python3 "${CLAUDE_SKILL_DIR}/scripts/imagegen.py" "PROMPT" --aspect 16:9 --out ./hero.jpg
```

On Windows without `python3`, use `python` instead.

## Steps

1. **Write the prompt.** First read sections 0 to 2 of [references/prompting-guide.md](references/prompting-guide.md), plus the section for this job: 3 photos, 4 text, 5 design and infographics, 6 editing, 7 reference images, 8 templates. Expand a thin request into a described scene that keeps the user's intent; text, brands and claims come only from the user. Done when subject, composition, light, style and every rendered string are decided.
2. **Generate.** About 40 seconds, but retries can take several minutes: use a Bash timeout of 600000 ms or run in the background.
3. **Open the image** and run every check in guide section 10.
4. **Fix by editing:** pass the result back with `--ref`, say what changes and what stays, one change per pass. After three or four passes, go back to the best earlier file.
5. **Report** the saved path, the provider, and every `note:` line.

## Options

| Option | Meaning |
|---|---|
| `--aspect` | `1:1` `2:3` `3:2` `3:4` `4:3` `9:16` `16:9` |
| `--ref PATH` | Source or reference image; repeat for several. Antigravity only |
| `--out PATH` | Output file (`.jpg` is native; `.png`/`.webp` need Pillow: `python3-pil` on Debian/Ubuntu). An existing file gets a `-2` sibling unless `--force` |
| `--prompt-file PATH` | Prompt from a UTF-8 file (`-` = stdin) |
| `--provider` | `auto` (default), `antigravity` (no fallback), `pollinations` (skip Antigravity) |
| `--seed N` | Pollinations only |
| `--timeout SECS` | Per Antigravity attempt, default 400 |
| `--json` | Machine-readable result |

Prompts containing quotes or newlines go through stdin or a file:

```bash
python3 "${CLAUDE_SKILL_DIR}/scripts/imagegen.py" --prompt-file - --aspect 3:4 <<'EOF'
Create a poster with the headline "FRESH AT 7AM" in a bold condensed sans-serif.
EOF
```

For non-English text, use Bash or a UTF-8 file: a Windows PowerShell 5.1 pipe turns it into `?`.

Edit:

```bash
python3 "${CLAUDE_SKILL_DIR}/scripts/imagegen.py" "Using the provided image, change only the backdrop to forest green. Keep everything else exactly the same." --ref ./hero.jpg --out ./hero-green.jpg
```

## Providers

**Antigravity (primary).** A headless `agy` session calls its `image-generator` subagent, which runs `generate_image` with your prompt unchanged. That session is denied file writes and shell commands. Needs `agy` signed in; each image also spends some Gemini quota (`agy usage`).

**Pollinations (fallback).** `auto` uses it only when Antigravity reports quota or capacity exhaustion; other failures are shown to you. It calls `https://image.pollinations.ai/prompt/{prompt}` without a key:

- A much weaker model: at most 768×768 pixels of area, a corner logo, unreliable text.
- One image per 45 seconds per IP; the script waits and retries.
- Text-to-image only, so edits cannot fall back.
- **The prompt goes to a third party and the image is cached publicly.** For private, client or unreleased material use `--provider antigravity`, or ask the user first.

After a fallback, tell the user the quality is clearly lower and that they can wait for the quota to reset instead.

## Exit codes

| Code | Meaning | Do |
|---|---|---|
| 0 | Image saved | Check it |
| 1 | Failed | Read the error. A safety refusal is final: tell the user, and rework the idea only with them |
| 2 | Bad command line | Fix the arguments |
| 3 | Quota exhausted, no fallback allowed | Wait for the reset, or (no `--ref`, nothing sensitive) rerun with `--provider pollinations` |

## When it breaks

Tests need no network or quota: `python3 -m unittest discover -s tests -v` from this folder (on a Windows machine without `python3`, use `python`). The script relies on behaviour checked on 2026-12-08 with `agy` 1.5.25: an `image-generator` subagent, the `generate_image` arguments, and images landing in `~/.gemini/antigravity-cli/brain/<conversation-id>/`. After an `agy` update, check those first. No real quota error has been seen yet: the match comes from message strings inside the `agy` binary.
