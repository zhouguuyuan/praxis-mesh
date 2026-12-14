---
name: praxismesh
description: Connect to PraxisMesh when the user needs persistent organizational tasks, role handoffs, or shared knowledge. Ordinary tasks do not require governance.
---

# PraxisMesh integration

Use this skill only when the user explicitly needs **persistent organizational tasks, role handoffs, or shared knowledge**. Ordinary one-off tasks do not require governance.

## Reliable startup

Check the instance status first. Confirm that the current directory is the project selected by the user before attaching a workspace. Read the organization command help before using organizational features:

```bash
{{command}} status
{{command}} workspace attach . --kind persistent
{{command}} organization --help
```

Before operating on tasks, appointments, claims, or memory, read the corresponding command's `--help` and use only the arguments actually listed by the current CLI. Do not guess arguments or treat a single execution as a persistent appointment. An `Agent` is an execution entity; a `Role` is an ongoing responsibility. Identity alone grants no permissions. Preserve native approvals and report unknown outcomes as unknown.

## Session integration boundaries

The installed Claude Code integration uses only this bounded SessionStart hook:

```bash
{{command}} hook --client claude-code
```

It reads `cwd` from the client's native stdin and registers a Workspace. It does not claim that an Agent has an appointment, a task is complete, or an event has fired. Skill integration does not automatically authorize spending, replay, or approvals, and does not install Stop gates. It does not copy transcripts, credentials, or project settings. Do not enable governance when it is unnecessary.

Before installing, upgrading, or removing an integration, run `{{command}} integration --help`. Use read-only `plan` and `status` commands to inspect the explicitly selected client root. Configuration is written only with an explicit `--apply`. Installing the platform does not install client integrations or authorize silently overwriting an existing integration.
