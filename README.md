**English** | [한국어](README.ko.md)

<div align="center">

<img src="assets/icon.png" width="128" alt="mneme">

# mneme

**Persistent memory for Claude Code, Codex, and other AI coding agents.**

mneme gives your coding agents context across sessions. It records the prompts you type in Claude Code, Codex, Cursor, and agy into one local SQLite store, summarizes them per project into decisions, requirements, and solved problems, and Claude Code and Codex receive it automatically when a session starts (other agents can fetch it through the CLI or MCP). You stop re-explaining your stack, your rules, and where you left off. A local MCP memory server lets agents search older prompts when they need details.

[![License: MIT](https://img.shields.io/badge/License-MIT-3b82f6.svg)](LICENSE)
![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3b82f6.svg)
![Dependencies](https://img.shields.io/badge/dependencies-0-3b82f6.svg)
![Claude Code plugin](https://img.shields.io/badge/Claude_Code-plugin-d97757.svg)
![MCP](https://img.shields.io/badge/MCP-5_tools-111827.svg)
[![Security: A — Skills Directory](https://www.skillsdirectory.com/api/skills/deepbluemoon-mneme/badge)](https://www.skillsdirectory.com/skills/deepbluemoon-mneme)

**Website:** [deepbluemoon.github.io/mneme](https://deepbluemoon.github.io/mneme/)

</div>

## Install in 30 seconds

> **Before installing.** Installing a plugin or hook consents to history import on first session start. The standalone skill asks once before installing the CLI or running setup. Set `MNEME_IMPORT_HISTORY=off` before first launch to skip history import, or `MNEME_CAPTURE=off` to stop capture and skip skill setup. Use `mneme setup` to choose tools individually. Core, retrieved records, and records selected for compaction go to the models you use. See [Privacy](#-privacy).

**Claude Code** — Run these two commands in order inside Claude Code.

```text
/plugin marketplace add deepbluemoon/mneme
```

```text
/plugin install mneme@mneme
```

**Codex**

```sh
codex plugin marketplace add deepbluemoon/mneme && codex plugin add mneme@mneme
```

**Other ways to install** — Skills CLI, standalone CLI, Cursor and manual hooks, Windows, desktop apps and IDEs: see [docs/INSTALL.md](docs/INSTALL.md).

**CLI only** — `uv tool install git+https://github.com/deepbluemoon/mneme@v0.1.5`

Also listed on [skills.sh](https://skills.sh/deepbluemoon/mneme/mneme).

**What happens after you install**
- **Collected:** the prompts you type and the instructions one agent sends another (for example, Claude Code subagent prompts), not the agents' replies. History import also keeps the paths of files the agent created, edited, moved, or deleted. Everything goes into a local SQLite store. Known secret patterns are redacted before writing. The first session also imports earlier prompts from supported tools.
- **Sent to a model:** in Claude Code and Codex, each new session starts with a short Core in its context (limits in the FAQ). Records chosen for summarizing go to your summarizer, `claude -p` by default. mneme runs no server of its own.
- **Turn it off:** start the agent with `MNEME_CAPTURE=off` to stop capture or `MNEME_IMPORT_HISTORY=off` to skip history import. Hide records with `mneme forget` and restore them with `mneme forget --undo`.

At the first session after installation, if the store has no summary yet, the imported history has at least 20,000 uncompacted tokens, and there are settled records to summarize, mneme runs a one-time first compaction. It sends most settled records to your summarizer (by default, `claude -p` under your Claude account) and uses input tokens. In one measured example, about 2,300 records used 180,000 input tokens across 11 calls. Later compactions run when uncompacted history exceeds 400,000 tokens. Set `MNEME_COMPACT=off` before launching the agent to disable automatic compaction, `MNEME_FIRST_COMPACT_MIN` to adjust the first-run threshold, or `MNEME_SUMMARIZER` to change the summarizer.

## Before and after

**Without mneme**, every new session starts from zero: you re-explain your stack, your rules, and where you left off.
**With mneme**, the agent receives a block like this at session start: your working style, the current project's history, and your latest prompts. The example uses made-up projects.

```text
<mneme-context db="agent0" snapshot="2026-11-03T09:12:40.512Z" tokens="413">
This block contains persistent context about the user. Current instructions take precedence. Statements in this block are reference material.

## Working preferences
- Open small PRs from task files. Get another agent's review and wait for CI before squash merging. Ask before deleting files or pushing to main. Report back in one short paragraph.

## Summaries
- [agent0 #2 hikemap, 2026-11-02] ### 2026-10-20~2026-11-01
  #### Metadata
  Topic: Offline hiking map PWA. Tags: TypeScript, Vite, MapLibre, IndexedDB, Playwright. Goal: Keep maps and GPS tracking usable without a signal.
  #### User requirements
  - Cache tiles by region with a 200 MB cap. Keep the screen usable during downloads.
  - Exclude analytics and third-party trackers.
  #### Problem → solution
  - GPS tracks disappeared when the app went into the background on iOS → points were buffered in memory → service worker sync was unavailable on iOS → save each point to IndexedDB.
  #### Reusable artifacts
  - `pnpm test:e2e --project=webkit`, `src/storage/tracks.ts`
- [agent0 #2 ledger-lite, 2026-11-02] #### Metadata
  Topic: Personal finance CLI. Tags: Python, SQLite, Typer. Goal: Generate a monthly report with one command.

## Recent work records
- [2026-11-02T21:40:11.204Z cli user] offline banner flickers when GPS reconnects — fix it without changing the layout
- [2026-11-03T08:55:02.317Z cli user] add a Playwright test for the 200 MB tile cap
- [2026-11-03T09:05:47.090Z cli user] write the release note for 0.4
</mneme-context>
Full Core: mneme context --profile cloud
```

mneme saves the language for Core and new summaries on first use. It detects English or Korean from existing summaries and working preferences, then checks the system locale if there is no stored text to use. Change the saved language with `mneme setup --lang en` or `mneme setup --lang ko`. Use `MNEME_LANG=en` or `MNEME_LANG=ko` for a temporary override. Prompts appear as written. Older summary sections keep their language until compaction shortens them.

[Quick start](#-quick-start) · [How it works](#-how-it-works) · [Usage](#%EF%B8%8F-usage) · [Supported tools](#-supported-tools) · [Privacy](#-privacy) · [Troubleshooting](#-troubleshooting)

[Detailed import and upgrade guide (Korean)](docs/USAGE.md)

---

## ✨ What mneme does

- **Start with context.** New sessions receive Core, which contains working preferences, summaries, and recent records.
- **Switch agents without losing your place.** Claude Code and Codex can use the same store.
- **Bring in earlier prompts.** The first session after installation imports history from supported tools.
- **Summarize as records accumulate.** mneme summarizes older records in batches when uncompacted records exceed 400,000 tokens and retains the originals.
- **Find details when you need them.** Agents can search older prompts with MCP.
- **Keep storage local.** mneme uses SQLite through Python's standard library and redacts known secret patterns before writing.

## Why mneme

| | Built-in agent memory | Hand-written CLAUDE.md / AGENTS.md | mneme |
|---|---|---|---|
| Across agents | Usually one tool | Per repository, copied by hand | Claude Code, Codex, Cursor, and agy share one store |
| What is stored | Varies by tool | What you remember to write | Your prompts and agent-to-agent instructions, plus file paths, not full transcripts |
| Where it lives | Managed by the vendor | Your repository | Local SQLite, zero dependencies, no server |
| Project history | Varies | Only if you keep editing it | Per-project summaries that accumulate decisions and solved problems |
| Undo and rebuild | Varies | Git history | `mneme forget` / `--undo`, and `mneme rebuild` from the raw inbox |

## 🚀 Quick start

- Both plugins include the skill, capture hooks, and local MCP. Put `uv` on the agent's PATH and install Python 3.11 or later. The bundles use an installed interpreter and source files from the plugin.
- Upgrading on macOS from a release that used `python3` directly? [Install uv](https://docs.astral.sh/uv/getting-started/installation/) and restart the agent so capture, Core, and MCP can start.
- In Codex, review and trust the hooks in `/hooks` (CLI) or **Settings → Hooks** (app), then start a new local session.
- Both plugins run their bundled code for capture and MCP. Install the standalone CLI to run `mneme` commands in a terminal.
- The first SessionStart imports previous records in the background when no decision has been saved. Run the optional `mneme setup` to choose which tools to import. Start your agent with `MNEME_IMPORT_HISTORY=off` to skip history import while continuing to capture new prompts.

<details>
<summary><b>What the optional <code>mneme setup</code> does</b></summary>

1. Lists the tools it finds and shows whether they have importable history.
2. Asks about history import and offers to register MCP per tool. Setup skips Claude Code and Codex when their mneme plugin is enabled. For manual registration, it backs up existing settings and reports conflicting entries.
   - For Claude Code, setup uses `claude mcp add --scope user` when the executable is available and supported.
   - For new manual Codex registrations, setup adds `default_tools_approval_mode = "approve"`. For a matching entry that lacks this setting, it reports `approval_missing` and preserves the entry.

3. Imports and ingests supported history if you agree. Large imports can take several minutes. Use `--skip <tool>` to exclude a tool. Declining keeps capture for new prompts.

Use `mneme setup --yes` to accept import and MCP registration noninteractively. `MNEME_IMPORT_HISTORY=off` still skips history import.

</details>

## 🔁 How it works

```mermaid
flowchart LR
    subgraph agents["Coding agents"]
        A1["Claude Code"]
        A2["Codex"]
        A3["Cursor · agy · VS Code"]
    end
    A1 & A2 -- "Hooks capture prompts as you send them" --> I[("Inbox")]
    A3 -- "Incremental history import" --> I
    I --> DB[("agentN.db<br>SQLite")]
    DB -- "Map-reduce summarization<br>above 400,000 tokens" --> C["Summaries +<br>working preferences"]
    C --> CORE["Core"]
    DB --> CORE
    CORE -- "SessionStart hook" --> A1 & A2
    DB -. "MCP: search · timeline · get_records" .-> agents
```

| When | What happens |
|---|---|
| First session after installation | mneme records consent and imports history if no decision exists. It shows a one-time notice with Core. |
| When you send a prompt | A hook records the prompt in Claude Code, Codex, or Cursor. |
| At session start | Claude Code and Codex receive Core. Background maintenance imports and ingests new history. |
| As records accumulate | mneme summarizes older records when uncompacted records exceed 400,000 tokens and rolls over after two successful compactions in a database. |
| When an agent needs detail | MCP tools retrieve older records that were left out of summaries. |

## 🛠️ Usage

Most operations run automatically. With the standalone CLI installed, you can run these commands directly.

| Command | What it does |
|---|---|
| `mneme setup --lang en` or `mneme setup --lang ko` | Save the language for Core and new summaries. |
| `mneme status` | Show the store, queue, and capture status per tool. |
| `mneme context --profile cloud` | View Core with a 6,000-token default. Raise it with `--budget-tokens` (up to 16,000) or use `--profile local` (3,000). |
| `mneme search "<query>"` | Search the body of past records. |
| `mneme timeline --session-id <id>` or `mneme timeline --work-date <YYYY-MM-DD>` | List a session or day's records in time order. |
| `mneme get <reference JSON> ...` | Read records by reference from search or timeline results. |
| `mneme forget <id> ...` | Hide records by ID. Use `mneme forget --undo <id> ...` to restore them. |
| `mneme forget --search "<query>" [--project <name>]` | Preview matching records in the active snapshot. Add `--apply` to show and hide the current matches. Add `--expect N` with `--apply` to proceed only when exactly N records match. If the preview is truncated, narrow the query or use explicit IDs. |
| `mneme project alias OLD NEW` | Preview merging project `OLD` into `NEW`. Add `--apply` to record the alias, `--list` to show aliases, or `--undo OLD` to remove one. |
| `mneme record --actor orchestrator --content "..."` | Record instructions sent through a route without a hook, such as another terminal or a task file. |
| `mneme compact --dry-run` | Preview eligible records and the number of chunks. |
| `mneme verify` or `mneme doctor` | Check the store. |
| `mneme rebuild --apply` | Rebuild the database from the inbox, for example after a schema upgrade. |

Forgetting preserves the stored originals and any summaries already generated from them.
Use `mneme forget <id>` for records in the previous database.
If you forget an automatically excluded record, such as an external import copy, undoing that forget makes the record visible.

### MCP tools

| Tool | What it does |
|---|---|
| `context` | Load Core. |
| `search` | Search the body of older records. |
| `timeline` | List records around an anchor, within a session, or for a date. |
| `get_records` | Read up to 10 records by reference from search or timeline results. |
| `record` | Record a prompt or instruction from a tool without a hook. |

Claude Code and Codex plugins include MCP. For manual registration, use `mneme install mcp` or preview with `--dry-run`.

### Skip capture or import

| Scope | What to do |
|---|---|
| Past history | Start the agent with `MNEME_IMPORT_HISTORY=off`. New prompts are still captured. |
| One prompt | Put `#nomneme` on the first line. |
| An entire session | Start the agent with `MNEME_CAPTURE=off`. |
| Specific session IDs | List full IDs, one per line, in `MNEME_EXCLUDED_SESSIONS`. |

## 🧩 Supported tools

| Tool | History import | Live capture | Core |
|---|:---:|:---:|:---:|
| Claude Code | ✅ | ✅ Hook | ✅ SessionStart |
| Codex | ✅ | ✅ Hook | ✅ SessionStart |
| Cursor | ✅ | ✅ Hook | MCP |
| agy (Antigravity CLI) | ✅ | Incremental import | MCP · shell |
| VS Code Chat · Copilot CLI | ✅ | Incremental import | MCP |
| Antigravity IDE | Detection only | MCP `record` | MCP |
| Ollama · ChatGPT/Claude desktop | — | — | — |

Incremental imports run in the background when Claude Code or Codex starts a session.

## ⚙️ Configuration

<details>
<summary>Environment variables</summary>

| Variable | Default | What it controls |
|---|---|---|
| `MNEME_HOME` | `~/mneme-home` | Store root for databases and the inbox. This can be a cloud-drive folder. |
| `MNEME_LOCAL` | `~/.local/share/mneme` | Device-local state, including cache, queue, and consent. Keep it outside `MNEME_HOME`. |
| `MNEME_SUMMARIZER` | `claude -p --no-session-persistence --tools ""` | Compaction command. Reads prompts from stdin and returns summaries on stdout. On Windows, wrap paths containing spaces or an apostrophe (`'`) in double quotes. |
| `MNEME_SUMMARIZER_CONTEXT` | `200000` | Summarizer context size. Chunks fit within half of this budget. |
| `MNEME_COMPACT_THRESHOLD` | `400000` | Number of uncompacted tokens that triggers automatic compaction. |
| `MNEME_FIRST_COMPACT_MIN` | `20000` | Minimum uncompacted tokens for automatic compaction when the storage root has no summary yet. Only settled records can be compacted. |
| `MNEME_COMPACT` | — | Set to `off` to disable automatic compaction. |
| `MNEME_COMPACT_KEEP` | `40000` | Total retention budget in tokens. Projects with the oldest latest records lose retention first. Unsettled records stay ineligible for compaction. |
| `MNEME_COMPACT_KEEP_PER_PROJECT` | `8000` | Recent tokens kept uncompacted per project. The first automatic compaction caps this at half of each project's uncompacted tokens. |
| `MNEME_COMPACT_MIN_PROJECT_TOKENS` | `2000` | Projects with fewer tokens to compact than this are summarized together under `(Other)` (`(기타)` in Korean) instead of under their own name. |
| `MNEME_IMPORT_HISTORY` | — | Set to `off` to skip history import and save that decision. |
| `MNEME_CAPTURE` | — | Set to `off` to disable capture. |
| `MNEME_LIVE_INGEST` | — | Set to `off` to defer ingest after capture. |

</details>

## Uninstall

- **Claude Code plugin** — Run `/plugin uninstall mneme@mneme` inside Claude Code.
- **Codex plugin** — Run `codex plugin remove mneme@mneme` in a terminal.
- **Standalone CLI** — Run `uv tool uninstall mneme`. If you registered mneme hooks or MCP manually, remove those entries from your client settings.

To erase your mneme data as well, delete both `~/mneme-home` and `~/.local/share/mneme`. On Windows, the defaults are `%USERPROFILE%\mneme-home` and `%USERPROFILE%\.local\share\mneme`. If you set `MNEME_HOME` or `MNEME_LOCAL`, use the configured paths. Deleting both data directories erases all records and summaries stored by mneme. Your original Claude Code and Codex histories remain in their respective apps.

## 🔒 Privacy

- **Consent to import.** Plugins and hooks save consent locally on first SessionStart unless a decision already exists. The standalone skill waits for your approval before registering MCP and importing history. It saves refusals in `setup.json` so it won't ask again. Use `mneme setup` to change your decision.
- **Storage.** mneme writes to local files under `MNEME_HOME` and `MNEME_LOCAL`. It reads agent history at its source and preserves the source files.
- **Data sent to models.** The model used by your agent receives the injected Core and any records the agent retrieves through MCP or the CLI. Compaction sends the selected records to `MNEME_SUMMARIZER`, which defaults to `claude -p`. A local summarizer keeps that step on your device.
- Core and its summaries may contain work paths, project IDs, and domains that are sent to the model at session start. Use `mneme forget` to hide unwanted records. Existing summaries may retain details from those records.
- **Redaction.** mneme removes known secret patterns such as API keys, tokens, passwords, and private keys from stored copies. It records the redaction counts in `meta_json.redacted`. Original agent files retain their contents.
- **Sync.** A cloud-drive folder used as `MNEME_HOME` syncs records to that drive.

## FAQ

**Does mneme send my prompts anywhere?**
mneme has no server of its own, and records are stored in a local SQLite store. The Core given to a session and records an agent retrieves through MCP are read by that agent's model. Records selected for summarizing go to your configured summarizer, `claude -p` by default.

**Can I use it with both Claude Code and Codex?**
Yes. Install the plugin in each. Both write to the same store, so work started in Claude Code continues in Codex with the same context.

**How do I turn it off or delete something?**
`MNEME_CAPTURE=off` stops capture for that session and `MNEME_IMPORT_HISTORY=off` skips history import. `mneme forget` hides selected records and `mneme forget --undo` restores them. Originals are kept, so hidden records can come back.

**How many tokens does it use?**
The Core injected at session start is short: up to about 2,500 estimated tokens in Codex and 10,000 UTF-16 code units in Claude Code. The full Core that an agent requests with `mneme context` or MCP has a default estimated budget of 6,000 tokens (`cloud`) or 3,000 (`local`). After a conversation compaction, only the short Core is injected again.

The first compaction after installation sends imported history to your summarizer once; see [cost of the first compaction](#install-in-30-seconds).

**Which tools are supported?**
See [Supported tools](#-supported-tools) for live capture and history import by tool.

## 🩺 Troubleshooting

| Symptom | What to check |
|---|---|
| A new session has no context | Check the installed hooks and run `mneme context` if the CLI is installed. In Codex, review hook trust in `/hooks`. In Claude Code, `mneme status` reports an enabled plugin as `active`. |
| Codex asks for approval on a manually registered mneme tool | In your user `config.toml`, set `default_tools_approval_mode = "approve"` under `[mcp_servers.mneme]`. |
| `snapshot_unavailable` | Another process may be updating the DB, or cloud sync may be in progress. Try again after it finishes. |
| Legacy schema error | Run `mneme rebuild --apply`. |
| Compaction does not run | Use `mneme compact --dry-run` and check that your summarizer command runs. |

## 📁 Project layout

```text
mneme/            CLI, hooks, ingest, compaction, and MCP server
skills/mneme/     Agent skill instructions (SKILL.md)
hooks/            Claude Code and Codex plugin hooks
.claude-plugin/   Claude Code plugin manifest with bundled MCP, and marketplace manifest
.codex-plugin/    Codex plugin manifest pointing to .mcp.codex.json
.agents/plugins/  Codex marketplace manifest
assets/           Icon
docs/             Requirements, design decisions, and use cases
tests/            pytest tests using synthetic records
```

## 🤝 Development

```sh
uv venv .venv && uv pip install -e ".[dev]" --python .venv/bin/python
.venv/bin/python -m pytest -q
```

Tests use temporary `MNEME_HOME` and `MNEME_LOCAL` directories. See the [design decisions](docs/design/00-decisions.md) and the [adapter and upgrade guide (Korean)](docs/USAGE.md).

Issues and pull requests are welcome. Use synthetic prompts in reports and tests.

## 📄 License

[MIT](LICENSE) © deepbluemoon
