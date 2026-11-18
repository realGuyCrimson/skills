# x-research runtime: what it is and how to rebuild it

Extracted on 2026-11-06 from Agent Reach 1.6.1's Twitter channel, which was the only part kept when Agent Reach was removed. The script drives the X commands of OpenCLI (github.com/jackwener/opencli) inside a CloakBrowser (stealth Chromium) profile that the user signed in to.

## Pieces (all under `~/.x-research`, or `X_RESEARCH_HOME`)

| Path | What |
|---|---|
| `venv/` | Python 3.11 with `cloakbrowser==0.6.3` and `playwright==1.64.1`; runs `xr_browser.py` |
| `cloak-binaries/` | The CloakBrowser Chromium build (146.0.7680.177.5) |
| `opencli/` | `@jackwener/opencli@1.8.7`, installed with `npm --prefix` |
| `browser/extension/` | OpenCLI Browser Bridge extension 1.0.26, unpacked |
| `browser/profile/` | The browser profile holding the X login |
| `browser/session.json` | X cookies saved while the browser runs and restored at launch (private; never read or print it) |
| `browser/state.json`, `last_used`, `last_search`, `browser.log`, `*.lock` | Runtime bookkeeping |

Node.js must be on `PATH` (or set `X_RESEARCH_NODE` to `node.exe`).

## How a command runs

1. `xr.py` takes `browser/command.lock`, so commands run one at a time.
2. If no owner is running, it starts `xr_browser.py` in the background with the venv's Python, in a hidden console (`CREATE_NO_WINDOW`, not `DETACHED_PROCESS`, so its own children inherit the hidden console and never open a window). The owner starts the OpenCLI Bridge daemon on `127.0.0.1:19825` (unless one already answers), opens CloakBrowser headless on the profile with the extension loaded, and records which Bridge context is this browser.
3. `xr.py` runs `node opencli/.../dist/src/main.js twitter <read command> -f json` with `OPENCLI_PROFILE` set to that context, then normalizes the rows.
4. The owner closes the browser and the daemon it started after 10 idle minutes, on `xr.py stop`, or when the window closes.

While it runs, any local program can send commands to the Bridge daemon on port 19825, so keep idle time short and stop it when done.

## Rebuild from scratch

```bash
uv venv --python 3.11 ~/.x-research/venv
uv pip install --python ~/.x-research/venv/Scripts/python.exe "cloakbrowser==0.6.3" "playwright==1.64.1"
CLOAKBROWSER_CACHE_DIR=~/.x-research/cloak-binaries ~/.x-research/venv/Scripts/cloakbrowser.exe install
npm install --prefix ~/.x-research/opencli "@jackwener/opencli@1.8.7"
```

Then unzip the `opencli-extension-*.zip` asset from the OpenCLI GitHub release that matches the package version into `~/.x-research/browser/extension/` (it must contain `manifest.json`), and have the user sign in with `xr.py login`.

Upgrade OpenCLI and the extension together, and pin both versions; a Bridge daemon of another version already running on port 19825 will not match.
