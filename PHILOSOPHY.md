# PraxisMesh

## Agents act. Roles persist. Humans decide.

PraxisMesh is an open framework for human-led Agent organizations. Its Entity–Role Decoupled Organization model (ERDO) separates the concrete Agent, enduring Role and dynamic Appointment. Tasks and knowledge should outlive a model call or session.

The platform naming change is breaking: distribution, Python import, CLI and `python -m` entry use `praxismesh`, without a new-platform `agentos` compatibility layer. Environment variables use `PRAXISMESH_*`; state defaults to `$XDG_DATA_HOME/praxismesh` or `~/.local/share/praxismesh`, with project configuration in `.praxismesh.toml`. Old data and configuration are left in place. The flat `praxismesh/` package starts with `python -m praxismesh`. Retired framework source and its dedicated deployment, governance skills and tests have been removed, while old production installations such as `~/.claude/AgentOS` remain untouched. Naming establishes neither public release, trademark/package-index clearance nor complete implementation. Code, tests and runtime evidence determine actual capability and acceptance.

## 1. Concrete identity

An Agent is the smallest independent, concrete work entity in an organization.

Each Agent has identifiable identity, lifecycle, capabilities and execution responsibility. Agent, Role, Model, Task and underlying process are separate concepts; rebuilding a primary session need not change the logical Agent identity.

## 2. Enduring responsibilities

A Role is an organizational responsibility that exists independently of a particular Agent.

Roles have explicit purpose, responsibilities, authority, queues, specialist knowledge and historical decisions. They may be vacant, and an organization may persist with no online Agents. A Workspace supplies the working environment; it is not the organization itself.

## 3. Exclusive appointments

An Agent may qualify for multiple Roles but formally hold at most one at a time.

Appointment is the sole assignment source of truth. Assignments are explicit, dynamic, revocable and recoverable after failure. A Role defaults to one active holder. Any multi-seat extension must explicitly define task claims and unique decision responsibility; it is not implied by the default design.

## 4. Work continuity

Tasks belong to Roles; execution records belong to Agents.

Agent termination, loss, replacement or model changes must preserve tasks, human directives, knowledge and deliverables. Save progress continuously with the work rather than depending on an exit-time handoff report. Recovery first inspects existing state and artifacts. Verify unknown irreversible external effects before attempting anything again.

## 5. Internal encapsulation

An Agent’s internal implementation is outside organizational division of responsibility.

Within native permissions and resource authorization, an Agent may use Subagents, Teammates, tools and heterogeneous models. Internal workers do not automatically become organization members, acquire roles or expand parent permissions. Their organizational results, consumption and responsibility belong to the parent Agent. Once the parent appointment expires, they cannot continue protected organization writes.

## 6. Human sovereignty

Humans retain the highest decision authority and may interact directly with any top-level Agent.

No mandatory central Agent mediates access. Separate advisory, execution and specialist decision authority; no Role may monopolize human information or authorization channels. Organization messages and task identity do not authorize deployment, money movement, expanded permissions or new spending.

## 7. General organizational intake

Any top-level Agent may be an entry point for a human accessing the organization.

Persist and route formal tasks and directives by their actual meaning rather than ignoring them because the receiving Agent holds another Role. Questions, tasks, ongoing directives and discussion remain distinct. Retain original input with an explicit unresolved status when ownership is unclear. Discussion never becomes a decision automatically, and keyword matches do not establish reliable semantic understanding.

## 8. Organizational memory

Knowledge belongs to the organizational scope of its meaning, not only the session that produced it.

Organization, Workspace, Role, Task and Agent memories need explicit sources, ownership, validity and access scope. Load active organization/role directives and current task constraints deterministically; retrieve historical knowledge and experience on demand. Retrieval never grants instruction authority. Invalidated directives retain necessary history while ceasing to apply.

## 9. Minimal coordination

Collaboration exists to advance actual work.

Coordinate for real dependencies, shared problems or specialist needs. Use Collaboration for temporary deep cooperation, Service for stable capabilities and Assistance for focused specialist support. Task slices bound temporary collaboration without routing every Role through a Planner. Avoid indiscriminate broadcasts, duplicate reviews, ceremonial reports and repeated progress requests.

## 10. Adaptive organization

Organization structure evolves around value streams, ongoing responsibility, cognitive load and observed collaboration cost.

Small projects use the simplest useful organization; larger ones separate domains and specialties as needed. Roles neither map mechanically to directories nor appear temporarily for every task. Splitting, merging or archiving Roles must handle unfinished work, active directives and necessary knowledge. Redrawing a chart is not delivery.

## 11. Capability decoupling

Agent, Role, Model, Session and Runtime are distinct concepts.

Models provide cognitive capability, Runtimes provide execution environments, Sessions carry interactions, Agents own execution responsibility and Roles own ongoing duties. Roles declare capability requirements rather than forcing a brand. Organization Core is independent of specific clients, gateways and SeatMux. Model unavailability must not alter persisted work ownership or trigger unauthorized paid fallback.

## 12. Deterministic foundations

Reliable program operations should not be repeatedly delegated to model judgment.

Deterministic code owns identity, assignments, task claims, state, concurrency and controlled-write consistency. Models supply understanding, reasoning, specialist judgment and creativity. Leases, heartbeats and fencing tokens protect verified operations. Database locks are not filesystem sandboxes and cannot automatically terminate Shells or isolate shared directories.

## 13. Outcome orientation

The organization exists to complete valuable work continuously, not to maintain its own complexity.

Protocols, Roles, modules, plugins and abstractions must improve quality, efficiency, cost, continuity or human control. Simplify or remove mechanisms that add no value. Process exit, a completed model turn, mock success and green status are insufficient evidence of task success. Preserve unknown, untested and failed outcomes honestly.

## Design and implementation boundaries

This document states design direction; it is neither an Agent runtime prompt nor an additional permission grant. Source development must not automatically migrate installed instances, import production credentials or business data, modify user settings, alter production routing or change running services.

Implementation favors a modular monolith, Python and SQLite, reusing Task/Run/Events and Runtime capabilities. Assignment locking, task claiming and resource-write conflicts are separate concerns, not one project-wide lock.

See [organization research and tradeoffs](docs/ORGANIZATION.md#research-and-tradeoffs) for theory and candidate implementation references. Book chapters, web cases and target architectures support design reasoning but do not substitute for repository implementation and actual acceptance.
