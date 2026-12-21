# Other ways to install

[← README](../README.md) · [한국어](INSTALL.ko.md)

The [README](../README.md#install-in-30-seconds) covers the Claude Code and Codex plugins. This page covers the other installs and platform details.

## Skills CLI and standalone CLI

**Skills CLI** — Install the skill with first-use setup.

```sh
npx skills add deepbluemoon/mneme --skill mneme
```

**Standalone CLI**

```sh
uv tool install git+https://github.com/deepbluemoon/mneme@v0.1.5
```

On the first turn, the standalone skill looks for the CLI on PATH and in `uv tool dir --bin`. If the CLI is missing or the channel reports `capture: none`, the agent asks once before installing the CLI or running `mneme setup --yes`. Setup registers local MCP for detected clients and imports supported history. It adds no hooks. The agent saves a refusal in `setup.json` and skips the prompt and setup if a decision already exists or `MNEME_CAPTURE=off`. Set `MNEME_IMPORT_HISTORY=off` to skip history only.

## Cursor and manual hooks

Install the CLI, preview the appropriate hooks, and merge the output into your user settings.

| Tool | Preview command | Settings file |
|---|---|---|
| Claude Code | `mneme install claude-code --dry-run` | `~/.claude/settings.json` |
| Codex | `mneme install codex --dry-run` | `~/.codex/hooks.json` |
| Cursor | `mneme install cursor --dry-run` | `~/.cursor/hooks.json` |

Choose either the plugin hooks or manually registered hooks for each client to avoid recording twice. Review and trust Codex hooks in `/hooks`. Import availability depends on your tool and OS. Automatic compaction uses the `claude` CLI by default. See [Configuration](../README.md#%EF%B8%8F-configuration) to choose another summarizer.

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

An existing Python 3.11 or newer also works if uv finds it. Use the [plugin install commands in the README](../README.md#install-in-30-seconds). Use native PowerShell for Codex on Windows, review its hooks, and start a new local session. The bundled launchers do not need a `python3` alias or Git Bash. The standalone Git install requires Git on PATH.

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

GUI apps may start with a different PATH from a login shell. If hooks or MCP cannot start, verify that the environment starting the app can resolve `uv` and that `uv python find '>=3.11'` succeeds. On Windows use `Get-Command uv`. Add the directory containing uv to the user PATH and fully restart the app or IDE after changing it. If using manual MCP registration, open [the installation preview](../README.md#mcp-tools) and register the absolute path to the installed mneme executable. Workspace paths can differ between the app and terminal. Open the intended project before testing capture.
