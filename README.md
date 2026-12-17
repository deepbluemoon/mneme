**English** | [한국어](README.ko.md)

<div align="center">

<img src="assets/icon.png" width="128" alt="mneme">

# mneme

**Carry your working context across coding agents.**

mneme collects prompts from Claude Code, Codex, Cursor, and agy on your device. It turns them into summaries and **working preferences** that follow you into new sessions.

[![License: MIT](https://img.shields.io/badge/License-MIT-3b82f6.svg)](LICENSE)
![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3b82f6.svg)
![Dependencies](https://img.shields.io/badge/dependencies-0-3b82f6.svg)
![Claude Code plugin](https://img.shields.io/badge/Claude_Code-plugin-d97757.svg)
![MCP](https://img.shields.io/badge/MCP-5_tools-111827.svg)

</div>

## Install in one line

> **Before installing a plugin or hook.** Installation counts as consent to import past agent records on the first session start. Set `MNEME_IMPORT_HISTORY=off` before the first launch to skip that import, or `MNEME_CAPTURE=off` to stop all capture. Use `mneme setup` to choose tools individually. Core, retrieved records, and records selected for compaction go to the models you use. Standalone CLI and skill-only installations do not enable hooks. See [Privacy](#-privacy).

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

**Skills CLI** — Install the skill instructions.

```sh
npx skills add deepbluemoon/mneme --skill mneme
```

**Standalone CLI**

```sh
uv tool install git+https://github.com/deepbluemoon/mneme
```

[Quick start](#-quick-start) · [How it works](#-how-it-works) · [Usage](#-usage) · [Supported tools](#-supported-tools) · [Privacy](#-privacy) · [Troubleshooting](#-troubleshooting)

[Detailed import and upgrade guide (Korean)](docs/USAGE.md)

---

## ✨ What mneme does

- **Start with context.** New sessions receive Core, which contains working preferences, summaries, and recent records.
- **Switch agents without losing your place.** Claude Code and Codex can use the same store.
- **Bring in earlier prompts.** The first session after installation imports history from supported tools.
- **Summarize as records accumulate.** mneme summarizes older records in batches when uncompacted records exceed 400,000 tokens and retains the originals.
- **Find details when you need them.** Agents can search older prompts with MCP.
- **Keep storage local.** mneme uses SQLite through Python's standard library and redacts known secret patterns before writing.

## 🚀 Quick start

- The **Claude Code plugin** includes the skill, capture hooks, and local MCP. It needs `python3` version 3.11 or later on PATH.
- The **Codex plugin** includes the same components. It needs `uv`, Python 3.11 or later, and a POSIX shell. After installation, review and trust the hooks in `/hooks`, then start a new session.
- Both plugins run their bundled code for capture and MCP. Install the standalone CLI if you want to run `mneme` commands in a terminal. The skills CLI installs the skill instructions only.
- The first SessionStart imports previous records in the background when no decision has been saved. Run the optional `mneme setup` to choose which tools to import. Start your agent with `MNEME_IMPORT_HISTORY=off` to skip history import while continuing to capture new prompts.

<details>
<summary><b>Cursor and manual hook setup</b></summary>

Install the CLI, preview the appropriate hooks, and merge the output into your user settings.

| Tool | Preview command | Settings file |
|---|---|---|
| Claude Code | `mneme install claude-code --dry-run` | `~/.claude/settings.json` |
| Codex | `mneme install codex --dry-run` | `~/.codex/hooks.json` |
| Cursor | `mneme install cursor --dry-run` | `~/.cursor/hooks.json` |

Choose either the plugin hooks or manually registered hooks for each client to avoid recording twice. Review and trust Codex hooks in `/hooks`. Import availability depends on your tool and OS. Automatic compaction uses the `claude` CLI by default. See [Configuration](#-configuration) to choose another summarizer.

</details>

<details>
<summary><b>What the optional <code>mneme setup</code> does</b></summary>

1. Lists the tools it finds and shows whether they have importable history.
2. Imports and ingests supported history if you agree. Use `--skip <tool>` to exclude a tool. Declining keeps capture for new prompts.
3. Offers to register MCP per tool. Setup skips Claude Code and Codex when their mneme plugin is enabled. For manual registration, it backs up existing settings and reports conflicting entries.
   - For Claude Code, setup uses `claude mcp add --scope user` when the executable is available and supported.
   - For new manual Codex registrations, setup adds `default_tools_approval_mode = "approve"`. For a matching entry that lacks this setting, it reports `approval_missing` and preserves the entry.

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
| `mneme status` | Show the store, queue, and capture status per tool. |
| `mneme context --profile cloud` | View Core. Use `--profile local` for a local model. |
| `mneme search "<query>"` | Search the body of past records. |
| `mneme timeline --session-id <id>` or `mneme timeline --work-date <YYYY-MM-DD>` | List a session or day's records in time order. |
| `mneme get <reference JSON> ...` | Read records by reference from search or timeline results. |
| `mneme record --actor orchestrator --content "..."` | Record instructions sent through a route without a hook, such as another terminal or a task file. |
| `mneme compact --dry-run` | Preview eligible records and the number of chunks. |
| `mneme verify` or `mneme doctor` | Check the store. |
| `mneme rebuild --apply` | Rebuild the database from the inbox, for example after a schema upgrade. |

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
| `MNEME_SUMMARIZER` | `claude -p --no-session-persistence --tools ""` | Compaction command. Reads prompts from stdin and returns summaries on stdout. |
| `MNEME_SUMMARIZER_CONTEXT` | `200000` | Summarizer context size. Chunks fit within half of this budget. |
| `MNEME_COMPACT_THRESHOLD` | `400000` | Number of uncompacted tokens that triggers automatic compaction. |
| `MNEME_COMPACT_KEEP` | `40000` | Number of recent tokens kept uncompacted. |
| `MNEME_IMPORT_HISTORY` | — | Set to `off` to skip history import and save that decision. |
| `MNEME_CAPTURE` | — | Set to `off` to disable capture. |
| `MNEME_LIVE_INGEST` | — | Set to `off` to defer ingest after capture. |

</details>

## 🔒 Privacy

- **Consent to import.** Installing the plugin or a capture hook counts as consent to import past records. The first SessionStart saves that decision locally and starts the import if no decision exists. A previously saved refusal still applies. Use `MNEME_IMPORT_HISTORY=off` or `mneme setup` to control history import.
- **Storage.** mneme writes to local files under `MNEME_HOME` and `MNEME_LOCAL`. It reads agent history at its source and preserves the source files.
- **Data sent to models.** The model used by your agent receives the injected Core and any records the agent retrieves through MCP or the CLI. Compaction sends the selected records to `MNEME_SUMMARIZER`, which defaults to `claude -p`. A local summarizer keeps that step on your device.
- **Redaction.** mneme removes known secret patterns such as API keys, tokens, passwords, and private keys from stored copies. It records the redaction counts in `meta_json.redacted`. Original agent files retain their contents.
- **Sync.** A cloud-drive folder used as `MNEME_HOME` syncs records to that drive.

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
.claude-plugin/   Claude Code plugin and marketplace manifests
.codex-plugin/    Codex plugin manifest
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
