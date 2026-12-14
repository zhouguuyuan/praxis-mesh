# Build with PraxisMesh

Help make ongoing work understandable across agent sessions: who holds a responsibility, what the task requires, and which evidence supports its outcome.

## Suggested first contributions

These are proposed starting points, not open or assigned issues. Check existing issues and follow [Contributing](../CONTRIBUTING.md).

| Outcome | Relevant files | Acceptance |
| --- | --- | --- |
| Explain task continuity with a local example | `docs/ORGANIZATION.md`, `README.md`, `README.zh-CN.md` | Create a task with a persistent role, reopen local state, and inspect the same task without calling a model |
| Clarify Core versus workbench prerequisites | `docs/AGENT_DEPLOYMENT.md`, `scripts/bootstrap.py` | A new reader can choose Core/API or full UI setup and distinguish `installed` from `ready` |
| Add a focused runtime-result fixture | `praxismesh/runtime/`, `tests/test_receipts.py` | Known success, explicit failure, and unknown completion remain distinct, using synthetic events |

Do not attach private memories, project maps, runtime credentials, or live session transcripts to public reports.

## Share continuity problems and reproducible experiments

| Candidate channel | A useful contribution |
| --- | --- |
| [Awesome AI Agents](https://github.com/e2b-dev/awesome-ai-agents) | Review categories and current contribution rules before proposing a task-continuity example |
| [Show HN](https://news.ycombinator.com/showhn.html) | A runnable local example that shows work surviving a session, with development-release limits |
| [DEV Community](https://dev.to/) | Explain the Agent/Role distinction through a concrete checkpoint and handoff |

### Short introduction drafts

**English:** PraxisMesh is a local-first framework for human-directed agent organizations. Agents execute work; roles retain responsibility. Workspaces, tasks, checkpoints, and knowledge share a common local platform exposed through CLI, SDK, API, and MCP.

PraxisMesh gives human-led Agent organizations a local-first foundation. Agents execute, Roles preserve continuity and people decide. Tasks, checkpoints and sourced knowledge connect work across sessions.

These are future announcement drafts. Follow venue rules, identify maintainership, and do not imply that a planned listing or experiment has already happened.

## A practical first month

1. **Week 1:** Observe a new reader creating and reopening a local task; fix the first continuity or setup obstacle.
2. **Week 2:** Publish one synthetic handoff example with commands and observable state.
3. **Week 3:** Invite a small documentation or runtime-fixture contribution from actual feedback.
4. **Week 4:** Review aggregate referral traffic and repeat feedback, then choose the next user problem to address.

For later single-agent versus multi-agent experiments, use the [benchmark guide](../benchmarks/README.md): publish inputs, budgets, acceptance tests, failures, and unmeasured cases. Do not infer productivity gains from turn counts or isolated success stories.

Use [GitHub Traffic](https://docs.github.com/en/repositories/viewing-activity-and-data-for-your-repository/viewing-traffic-to-a-repository) within its reporting window. No prompt or memory collection is needed for basic adoption feedback.

Suggested repository description: `Local-first framework for human-directed agent organizations: persistent roles, tasks, checkpoints, and shared knowledge.`

Suggested topics: `ai-agents`, `local-first`, `task-management`, `mcp`, `python`, `agent-framework`. These are proposals, not applied settings.

## Editorial references

[uv](https://github.com/astral-sh/uv) informed value → installation → example ordering. [FastAPI](https://github.com/fastapi/fastapi) informed the run → inspect-result walkthrough. Neither supplies performance evidence for PraxisMesh. [Finding users](https://opensource.guide/finding-users/) supports problem-led community building.
