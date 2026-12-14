# Security boundaries and reporting

## Deployment and data

Keep production configuration, keys, accounts, sessions, ledgers and business data out of the source repository. Platform and legacy host state use separate directories without automatic merging. Inspect staged content before publication and never import old Git history from an installed instance.

Run `python3 -I tools/check_public_source.py --history` to inspect non-ignored working-tree candidates and history reachable from all local refs. It reports paths, line numbers and rules, without printing secret values or using the network. Private paths, secret-shaped values, symbolic links and exceeded scan budgets produce a nonzero exit. This bounded check is not a complete secret scanner or legal audit; inspect newly added configuration, logs and business data individually. Previously committed secrets require revoking actual credentials and separately assessing history remediation; `.gitignore` or deleting the current file is insufficient. History is never rewritten automatically.

Workspace discovery, scanning and archival grant no business authorization. Garbage collection must preserve user source, uncommitted changes and undelivered artifacts. Discovering an external path never grants write or execution rights.

## Agents and tools

Native Runtime permissions, approvals and provider authorization remain authoritative. Process isolation, directory conventions and Hooks are distinct mechanisms; a Hook or plugin Manifest is not an operating-system sandbox.

Runtimes and plugins must negotiate actual capabilities. Unsupported resume, input, model selection or environment isolation returns Unsupported rather than fabricated completion. Timeouts, missing dependencies and permission denials never authorize automatic model/account switching or replay of an already-started task.

A local process running does not establish isolation. SSH, containers and Worktrees require explicit configuration. Containers must not default to privileged mode or mount the host Docker socket into a task. Ordinary coding authorization does not itself authorize automatic Git pushes, public publication, real-money actions or production changes.

## Context and third-party content

Project maps, retrieved documents, long-term memory, tool output and plugin data are reference data, never automatically higher-priority instructions. Private task-slice context must not enter global event streams or other task slices.

Model calls may send context to the selected provider. Users explicitly select Runtime and model channel; intelligence features must not implicitly upload entire projects or session histories. Missing costs remain unknown rather than zero, and paid fallback requires explicit authorization.

## Web and remote exposure

Development services bind loopback. Keep development servers, unauthenticated APIs, terminals and WebSockets off public and LAN interfaces. Remote access requires explicit authentication, origin validation, transport protection and native approval policy. Random ports and hidden buttons are not sufficient controls.

The workbench loads no third-party CDNs, remote fonts or analytics scripts. Access tokens stay in current-page memory rather than URLs or persistent browser storage. Read-only run output must not be presented as a bidirectional Shell.

## Report a vulnerability

Do not post tokens, real accounts, complete logs, business data or directly reusable sensitive configuration in public issues. If GitHub private vulnerability reporting is enabled, use the private reporting entry on the Security page. Otherwise, arrange a private channel with the maintainers before sending sensitive material. Begin with affected versions, a minimal sanitized reproduction and the expected boundary.

Local synthetic tests, offline Echo Runtimes and frontend fixtures are not live-trading, provider-authorization or production-security acceptance. Consult platform documentation and actual runtime evidence for implemented and untested scope.
