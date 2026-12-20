"""Machine-injected prompt prefixes shared by capture, import and replay."""

COMMAND_OUTPUT = ("<bash-stdout", "<bash-stderr", "<local-command-stdout", "<local-command-stderr")
# Claude Code compaction text; it also reaches other tools when pasted or forwarded (D28).
COMPACT_SUMMARY = ("This session is being continued from a previous conversation",)
MACHINE = COMMAND_OUTPUT + COMPACT_SUMMARY
INJECTED = MACHINE + (
    "<local-command", "<command-", "<system-reminder", "<task-notification", "<agent-message",
)
CODEX_INJECTED = INJECTED + ("<environment_context>", "# AGENTS.md")

# Ambient suggestion threads can look like ordinary Desktop sessions or lack
# metadata entirely. Match their headers only on new Codex inputs, never replay.
CODEX_INPUT_PREFIXES = CODEX_INJECTED + (
    "# Overview\n\nGenerate 0 to 3 hyperpersona",
    "You are an expert at upholding safety and compliance standards for Codex ambient suggestions",
)

PREFIXES = {
    "cc:": INJECTED, "codex:": CODEX_INJECTED, "agy:": CODEX_INJECTED,
    "vscode-chat:": CODEX_INJECTED, "copilot-cli:": CODEX_INJECTED,
    "cursor:": CODEX_INJECTED,
}
