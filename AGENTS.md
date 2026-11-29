# Repository instructions

These instructions apply throughout this repository.

- For every project change, update both [Deploy.md](Deploy.md) and [Runtime.md](Runtime.md) in the same change. Keep installation, configuration, runtime commands and verification steps consistent with the implementation. When a change affects only one workflow, use a short, relevant impact or verification note in the other guide.
- Check documented service names, file paths, environment settings, command syntax and cross-references against the repository. Use placeholders for credentials and tenant data.

## Release notes and change logs

- For every Git commit that updates the project, create a distinct operator-facing Markdown release note in `release-note/` and include it in that same commit. Use `YYYY-MM-DD-<release-or-change>.md`. Explain what changed, who is affected, and any upgrade, configuration or verification steps. Use the approved release/build identifier when available. Mark an unshipped update as unreleased.
- Structure each release note with `## New features` followed by `## Known issues`. Give each feature a name and explain what it enables for operators. Include relevant setup and verification with the feature. For a known issue, describe the affected condition, impact and workaround when available. If no issues were documented, say so explicitly.
- For each project change, append its summary to `changelog/change-log-DD-MM-YY` using the project date in Asia/Singapore. Create the file for that date when needed. Multiple updates on the same date share one file. Preserve earlier entries and use a separate file for each date.
- The Docusaurus build reads both history directories and the canonical project guides. Before committing, rebuild the administrator guide and verify the new note and dated entry appear under **Production Release Notes** and **Change Log**. Keep the underlying Markdown and log files as the source of truth.

## AP syslog changes

- Keep UDP and TLS admission tied to the direct peer address and current discovered AP in the selected workspace. Keep message-supplied hostnames out of identity resolution. When changing syslog, exercise the TLS emulator and the provisioned AP log query, including rejection and cross-AP isolation.
