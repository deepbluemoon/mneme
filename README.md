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

> **Before installing.** Installing the plugin, hook, or skill counts as consent to import past agent records. The plugin or hook imports on first session start. With the skills CLI, the agent can install the mneme CLI and run setup on first use. Set `MNEME_IMPORT_HISTORY=off` before the first launch to skip history import, or `MNEME_CAPTURE=off` to stop capture and skip automatic skill setup. Use `mneme setup` to choose tools individually. Core, retrieved records, and records selected for compaction go to the models you use. See [Privacy](#-privacy).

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

**Skills CLI** — Install the skill with first-use setup.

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

- Both plugins include the skill, capture hooks, and local MCP. Put `uv` on the agent's PATH and install Python 3.11 or later. The bundles use an installed interpreter and source files from the plugin.
- Upgrading on macOS from a release that used `python3` directly? [Install uv](https://docs.astral.sh/uv/getting-started/installation/) and restart the agent so capture, Core, and MCP can start.
- In Codex, review and trust the hooks in `/hooks` (CLI) or **Settings → Hooks** (app), then start a new local session.
- Both plugins run their bundled code for capture and MCP. Install the standalone CLI to run `mneme` commands in a terminal.
- With the skills CLI, the agent looks for mneme MCP tools and the CLI on PATH or in `uv tool dir --bin` on the first turn. If neither is available, it uses `uv` to install the CLI, then runs `mneme setup --yes` unless a setup decision already exists. It also runs setup for an existing CLI when capture is absent and there is no saved decision. If `uv` is missing, the agent gives the install command and continues. The skill itself adds no capture hooks.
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
2. Asks about history import and offers to register MCP per tool. Setup skips Claude Code and Codex when their mneme plugin is enabled. For manual registration, it backs up existing settings and reports conflicting entries.
   - For Claude Code, setup uses `claude mcp add --scope user` when the executable is available and supported.
   - For new manual Codex registrations, setup adds `default_tools_approval_mode = "approve"`. For a matching entry that lacks this setting, it reports `approval_missing` and preserves the entry.

3. Imports and ingests supported history if you agree. Large imports can take several minutes. Use `--skip <tool>` to exclude a tool. Declining keeps capture for new prompts.

Use `mneme setup --yes` to accept import and MCP registration noninteractively. `MNEME_IMPORT_HISTORY=off` still skips history import.

</details>

## Windows

Install uv and Python from PowerShell. After WinGet finishes, reopen PowerShell so it sees the new PATH.

```powershell
winget install --id astral-sh.uv -e
```

```powershell
uv python install 3.13
Get-Command uv
uv python find '>=3.11'
```

An existing Python 3.11 or newer also works if uv finds it. Use the [plugin install commands above](#install-in-one-line). Use native PowerShell for Codex on Windows, review its hooks, and start a new local session. The bundled launchers do not need a `python3` alias or Git Bash. The standalone Git install requires Git on PATH.

- The default store is `%USERPROFILE%\mneme-home`. Device-local state is in `%USERPROFILE%\.local\share\mneme`. Use absolute paths for `MNEME_HOME` and `MNEME_LOCAL` overrides so hooks and MCP share the same store.
- mneme uses UTF-8 for its CLI and MCP streams. PowerShell can decode native command output using the console encoding (for example, CP949) when piping it or assigning it to a variable. If the text is garbled, run `[Console]::OutputEncoding = [Text.Encoding]::UTF8` in that PowerShell session before capturing the output.
- Claude Code does not auto-update plugins from the mneme marketplace by default. Run `/plugin marketplace update mneme` to refresh the listing and use **Update now** on `mneme` in the Installed tab to update the plugin.
- Use the bundled plugins for SessionStart on native Windows. The standalone Claude Code and Codex hook previews still use POSIX syntax for SessionStart. Some history adapters require macOS paths or formats. WSL is a separate environment and needs its own uv, Python, and configuration.

## Desktop apps and IDEs

These paths are for **local sessions**. Cloud sessions do not use the mneme database on your computer.

| Environment | Install | Prompt capture and Core | MCP |
|---|---|---|---|
| Claude Desktop **Code** tab | In a local session, open **Add plugins** or **Plugins → Browse plugins**. If the repository marketplace is unavailable there, install at user scope in the CLI and use the same Claude Code settings. | Bundled hooks handle live capture and SessionStart. | Bundled local server. |
| Claude Code for VS Code | Install at user scope from the Claude Code CLI with the same settings directory as the extension, then reload the window. | Bundled hooks in local Claude Code sessions. | Bundled local server. |
| Claude Code for JetBrains | Install the JetBrains integration and the Claude Code CLI separately. Install mneme in Claude Code running in the IDE terminal. | Same as the connected local CLI. | Same as the connected local CLI. |
| Codex in the ChatGPT desktop app | Add the repository marketplace with the Codex CLI, then select it in the app's Plugins directory. Use the same Codex home for both. Review hooks in **Settings → Hooks**. | Bundled hooks in trusted local sessions. | Bundled local server. |
| Codex IDE extension | Use the standalone CLI, optionally install the skill with the Skills CLI, and register MCP in the extension's Codex settings. | Manual hooks where supported. On native Windows, use MCP for Core and recording. | Manual registration in the active `config.toml`. |

GUI apps may start with a different PATH from a login shell. If hooks or MCP cannot start, verify that the environment starting the app can resolve `uv` and that `uv python find '>=3.11'` succeeds. On Windows use `Get-Command uv`. Add the directory containing uv to the user PATH and fully restart the app or IDE after changing it. If using manual MCP registration, open [the installation preview](#mcp-tools) and register the absolute path to the installed mneme executable. Workspace paths can differ between the app and terminal. Open the intended project before testing capture.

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

- **Consent to import.** Installing the plugin, a capture hook, or the skill counts as consent to import past records. If there is no saved decision, the first SessionStart or the skill's first-use setup saves the decision locally and starts the import. A previously saved refusal still applies. Use `MNEME_IMPORT_HISTORY=off` or `mneme setup` to control history import.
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
