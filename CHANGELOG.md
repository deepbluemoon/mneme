# Changelog

All notable changes to mneme are documented here. This changelog follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [0.1.5] - 2026-12-21

### Fixed

- Windows summarizer commands preserve backslashes in paths. Timed-out
  summarizers and their child processes are terminated.
- CLI and MCP output use UTF-8 and LF line endings on Windows.
- Windows readers can use a verified temporary copy when the SQLite cache is
  held open. Closing the reader removes the copy.

### Changed

- CI runs the test suite on Ubuntu and Windows.

## [0.1.4] - 2026-12-21

### Added

- Preview affected project summaries with `mneme compact --resummarize`. Add
  `--apply` to rebuild them from records that are still visible after
  `mneme forget`.

### Changed

- Automatic compaction can rebuild affected summary periods. When manual
  action is needed, status shows the command in the configured language.

## [0.1.3] - 2026-12-21

### Changed

- Core now keeps recent prompts with at least 20 UTF-8 bytes after whitespace
  normalization. This lets short Korean prompts qualify.
- Setup, hook installation, and diagnostics use the configured English or
  Korean language in more places.

### Fixed

- Failed MCP registration through the client CLI now reports the reason.
  Manual registration guidance identifies the settings file to update.

## [0.1.2] - 2026-12-21

### Added

- Use `mneme --version` to check the installed release.
- Interactive setup explains what mneme stores, what it sends to models, and
  how to opt out before asking to import history.

### Changed

- Setup, status, and compaction previews show more guidance in the configured
  English or Korean language.

### Fixed

- Running setup without a terminal preserves the existing history-import
  decision unless consent is explicitly supplied.
- Claude Code history discovery respects `CLAUDE_CONFIG_DIR`.

## [0.1.1] - 2026-12-21

### Added

- Use `mneme setup --lang en` or `mneme setup --lang ko` to choose the language
  for Core and newly generated summaries.
- Use `mneme project alias` to group project names across Core, compaction,
  and search.

### Changed

- After a database rollover, Core uses its regular context budget to show
  summaries from the previous database and gives the current project priority.

### Fixed

- Compaction avoids duplicate date-range headings and falls back to the
  detected language if saving the language setting fails.

### Security

- CI pins GitHub Actions to commit SHAs and installs development dependencies
  from a lockfile. A security policy provides a private reporting channel.

## [0.1.0] - 2026-12-20

### Added

- Initial public release. Capture new prompts and import supported history into
  local SQLite. Carry working preferences, project summaries, and recent
  prompts into new sessions with Core. Search past records through the CLI or
  local MCP and hide selected records with `mneme forget`.

[0.1.5]: https://github.com/deepbluemoon/mneme/compare/v0.1.4...v0.1.5
[0.1.4]: https://github.com/deepbluemoon/mneme/compare/v0.1.3...v0.1.4
[0.1.3]: https://github.com/deepbluemoon/mneme/compare/v0.1.2...v0.1.3
[0.1.2]: https://github.com/deepbluemoon/mneme/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/deepbluemoon/mneme/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/deepbluemoon/mneme/tree/v0.1.0
