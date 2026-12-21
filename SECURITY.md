# Security policy

## Supported versions

mneme 0.1.x receives security fixes.

## Reporting a vulnerability

Use GitHub private vulnerability reporting to share the affected version, impact, and steps to reproduce with the maintainers. In the repository, open **Security**, select **Advisories**, then choose **Report a vulnerability**. [Open the private reporting form](https://github.com/deepbluemoon/mneme/security/advisories/new).

Use synthetic data in your report and keep vulnerability details out of public issues.

## Data handling

- mneme stores captured records in local files. If you place `MNEME_HOME` in a cloud-drive folder, your drive provider syncs those records.
- The agent's model receives the Core context and any records the agent retrieves. Compaction sends selected records to the configured summarizer, which uses Claude by default.
- Redaction covers known secret patterns in captured copies. Original agent history retains its contents.
