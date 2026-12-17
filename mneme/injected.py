"""Machine-injected prompt prefixes shared by capture, import and replay."""

COMMAND_OUTPUT = ("<bash-stdout", "<bash-stderr", "<local-command-stdout", "<local-command-stderr")
INJECTED = COMMAND_OUTPUT + (
    "<local-command", "<command-", "<system-reminder", "<task-notification", "<agent-message",
)
CODEX_INJECTED = INJECTED + ("<environment_context>", "# AGENTS.md")

PREFIXES = {
    "cc:": INJECTED, "codex:": CODEX_INJECTED, "agy:": CODEX_INJECTED,
    "vscode-chat:": CODEX_INJECTED, "copilot-cli:": CODEX_INJECTED,
    "cursor:": CODEX_INJECTED,
}
