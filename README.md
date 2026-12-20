# skills

Agent skills, installable with [`npx skills`](https://github.com/vercel-labs/skills).

## Install

All skills, for Claude Code, for your user account:

```bash
npx skills add realGuyCrimson/skills -g -a claude-code -s '*' -y
```

One or a few:

```bash
npx skills add realGuyCrimson/skills -g -a claude-code -s web-research -s web-intel
```

List without installing: `npx skills add realGuyCrimson/skills --list`.
Update later: `npx skills update -g`.

## Skills

| skill | what it does | needs |
|---|---|---|
| anti-ai-writing | Avoid the tells of AI-written prose | nothing |
| delegate | Hand work to DeepSeek and Gemini CLI workers | Python 3.8+, bash, `opencode` and/or `agy`, logged in |
| imagegen | Generate and edit images | Python 3, `agy` (falls back to Pollinations) |
| last30days | Research the last 30 days | Python 3; see its SKILL.md |
| taste-skill | Design and critique websites and dashboards | Node.js |
| web-intel | Bulk and structured web data | Python 3, API keys |
| web-interface-guidelines | Review UI code | nothing |
| web-research | Everyday web search, reading and research | Python 3, API keys (some routes work without) |
| x-research | X research relayed by hand through Grok | Python 3 |

## API keys

`web-research` and `web-intel` read keys from environment variables or from a `.env` file in the skill's folder. Keys are never in this repo. The names are in each skill's `.env.example`.

Set them as environment variables: an update or reinstall replaces the skill folder and deletes a `.env` you put there.
