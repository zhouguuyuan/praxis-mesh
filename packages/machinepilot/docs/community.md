# Build with MachinePilot

Help a Linux user complete a maintenance task with a plan they understand and permissions they can inspect.

## Suggested first contributions

These are proposals, not open or assigned issues. Check existing issues before starting; follow [Contributing](../CONTRIBUTING.md) for setup and tests.

| Outcome | Relevant files | Acceptance |
| --- | --- | --- |
| Clarify the read-only health walkthrough | `examples/resources/host-health.yaml`, `README.md`, `README.zh-CN.md` | A fresh isolated instance reaches a visible health result without model credentials or managed-file writes |
| Improve one plugin's recovery explanation | `src/machinepilot/plugins/`, `docs/platform.md` | Identify one operation, its permissions, and whether recovery is supported; avoid blanket rollback claims |
| Explain deployment diagnostics | `docs/deployment.md`, `src/machinepilot/platform_cli.py` | Document a sanitized failure and recovery path using existing CLI flags, without changing a real service |

Start with temporary resources. Never attach private policies, filesystem inventories, backup credentials, or real execution databases to public issues.

## Share where maintenance is already discussed

| Candidate channel | A useful contribution |
| --- | --- |
| [Self-hosted community](https://www.reddit.com/r/selfhosted/) | A read-only host-health walkthrough with the sandbox prerequisites and early-release limits |
| [Awesome Selfhosted](https://github.com/awesome-selfhosted/awesome-selfhosted) | Review current categories and contribution rules before proposing a listing |
| [DEV Community](https://dev.to/) | A practical explanation of why maintenance previews must expire when resource identity changes |

### Short introduction drafts

**English:** MachinePilot brings Linux cleanup, backups, host health, and other maintenance tools into one local resource-based workspace. Preview a plan, authorize the resource, and inspect the result through the shared CLI and Web console. The first read-only health example runs without AI credentials.

**中文：** MachinePilot 让日常 Linux 维护有计划、有授权、有记录。清理、备份、健康与服务等工具共享本机工作台；先预览，再执行。第一次体验从只读健康检查开始，无需模型密钥。

These are future publishing drafts. Identify yourself as a project contributor, follow each venue's current rules, and do not organize voting or imply a community endorsement.

## A practical first month

1. **Week 1:** Observe a new user completing the isolated health example; fix concrete setup friction.
2. **Week 2:** Share one reproducible maintenance case using disposable resources and explicit recovery boundaries.
3. **Week 3:** Create scoped issues from actual feedback, with one outcome and a falsifiable check each.
4. **Week 4:** Review aggregate traffic, completed onboarding, and repeat feedback. Continue channels that bring actual users.

[GitHub Traffic](https://docs.github.com/en/repositories/viewing-activity-and-data-for-your-repository/viewing-traffic-to-a-repository) has a limited reporting window. Avoid collecting private host inventories to measure adoption.

Suggested repository description: `Local-first Linux maintenance with previewable plans, resource-scoped permissions, and a shared CLI and Web console.`

Suggested topics: `linux`, `maintenance`, `self-hosted`, `automation`, `local-first`, `python`, `backup`. These settings are proposed, not applied.

## Editorial references

[uv](https://github.com/astral-sh/uv) informed the concise value → install → example structure. [FastAPI](https://github.com/fastapi/fastapi) informed the run → inspect-result walkthrough. Their benchmark claims do not transfer to this project. [Finding users](https://opensource.guide/finding-users/) supports sharing useful, specific workflows rather than chasing stars.
