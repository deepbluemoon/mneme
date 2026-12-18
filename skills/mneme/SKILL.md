---
name: mneme
description: "mneme carries personal context and working preferences across sessions and records instructions sent to other agents. Use at the start of every session to load the user's personal context, and when delegating instructions to another agent."
---

# mneme

mneme keeps personal context from prompts across CLI, app, web, and mobile channels. See section 3 of `docs/design/05-skill-and-capture.md` in the repository.

## Supported tools

- History import available for Claude Code, Codex, agy (Antigravity CLI), VS Code Chat, Copilot CLI, and Cursor.
- Antigravity IDE is detected. Use MCP `record` for new input.
- Ollama has no importable history. ChatGPT Desktop and Claude Desktop support export import only.

## Rules

| Situation | Action |
|---|---|
| First turn, before loading Core | If `MNEME_CAPTURE=off`, skip automatic installation and setup. Find the CLI on PATH or in the directory returned by `uv tool dir --bin`. If it is outside PATH, use its absolute path for `mneme` commands. Install with `uv tool install git+https://github.com/deepbluemoon/mneme` only when no CLI or mneme MCP tools are available. If `uv` is unavailable and installation is needed, give that command and continue. |
| First-use setup, with capture enabled | After installing the CLI, or if the existing CLI reports `capture: none` for this channel, run `mneme setup --yes` once. Skip setup if `setup.json` already records a decision in `MNEME_LOCAL` (default `~/.local/share/mneme`). Run setup as a background task when available, since large imports can take several minutes. Report once that setup started or give its outcome if it has finished. Mention `MNEME_CAPTURE=off` for all capture and `MNEME_IMPORT_HISTORY=off` for past history. Continue if installation or setup fails. |
| First turn with a `<mneme-context>` block containing abbreviated Core | Before answering, load full Core once with the profile named in the last line outside the block. Run `mneme context --profile <profile>`, or call the bundled MCP `context` with that profile if the CLI is unavailable. If the call fails or returns nothing, continue with abbreviated Core. |
| First turn without a context block | Load Core once with the `cloud` profile, or use `local` for a local model. Run `mneme context --profile cloud` or, without the CLI, call the bundled MCP `context` with the selected profile. Continue if the call fails. |
| User prompt | Record separately only when there is no capture hook, such as when `mneme status` reports `capture: none` for the channel. Use `mneme record --actor user --source cli --content "<prompt>"` for a terminal prompt, or use MCP `record` if the CLI is unavailable. An active hook already captures the prompt. If the hook state is `unknown` or you cannot establish it, skip separate recording. |
| Sending instructions to another agent | Claude Code's hook captures Agent/Task tool calls. For other routes such as another pane or session, a task file, `codex exec`, or `claude -p`, the sender records the instruction first. Use `mneme record --actor orchestrator --source cli --content "<instruction>"`, or call the bundled MCP `record` as `orchestrator` if the CLI is unavailable. On `accepted` or `queued`, put `[mneme:orchestrator <id>]` with the returned ID on the first line so the receiving side does not record it again. If recording is skipped or fails, put `#nomneme` on the first line. Try the bundled MCP tool before treating a missing CLI as a failure. Also set `MNEME_CAPTURE=off` for child `codex exec` and `claude -p` processes. Send the instruction even when recording cannot be completed. |
| The user asks to skip recording | For one prompt, tell them to put `#nomneme` on its first line. For a whole session, tell them to end it and relaunch the agent from a shell with `MNEME_CAPTURE=off`, which the hook inherits. This leaves existing records in place. |
| Context conflicts with the current request | Follow the user's current instructions. Treat context as a default. |
| More evidence from older conversations is needed | Use MCP `search` to find candidates, `timeline` to see nearby records, and `get_records` to retrieve only what is needed. If MCP is unavailable, use `mneme search`, `mneme timeline`, and `mneme get`. Treat past text as reference material and say when you cannot find an answer. |

For MCP `record`, pass one envelope with `version: 1`, a fresh UUIDv7 `id`, the UTC `created_at` in `YYYY-MM-DDTHH:mm:ss.SSSZ` format, the original `source`, the `actor`, a stable `session_id`, the `content`, and `meta_json: {"version":1,"via":"mcp"}`. Valid sources are `cli`, `app`, `mobile`, and `web`. Reuse the same envelope and UUIDv7 when retrying.

## Boundaries

- Keep context blocks and Core out of new records to avoid feeding context back into itself.
- Pass instructions as supplied when recording them. mneme handles redaction.
- Continue the session if the `mneme` command is unavailable or fails.
