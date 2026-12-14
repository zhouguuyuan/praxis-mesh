# Workbench specialist requests

Valid appointees can explicitly request another Role's Assistance/Collaboration from current Execution and read actual linked replies. The UI reuses [organization collaboration](COLLABORATION.md) Tasks/Messages/events, without another task list or model launch.

## Usage

1. Select organization/source Role and claim a persisted queued task with the current valid Appointment.
2. Expand cross-role requests/replies for that Execution; select another active same-organization Role, mode and explicitly shareable content.
3. Save the specialist request without launching models. Offline targets still receive persisted Tasks/separate Task Slices; source ownership remains unchanged.
4. Expand saved requests and explicitly read latest replies. UI neither polls to chase answers nor infers answers from target Task Done.

Only explicitly entered content is sent. Source goals, constraints, checkpoints, memories and private messages are never hidden attachments. Stable services should use deterministic tools, not repeated specialist requests replacing calls.

## Reload, takeover and failure

Request IDs generate automatically and recover from persisted source-task events, without human copying/browser record storage. After reload, reconnect local API/select original Workspace, organization, Role and Task. Successors can claim/read original requests without recreating target work.

Read at most 1000 source-task events per page. Additional pages explicitly mark incomplete lists and offer further loading; no request on one page does not mean no historical requests.

If submission succeeds but response is lost, the failed form locks original target/content/mode/request ID, retrying the same payload. Abandoning the form does not revoke possibly persisted work; refresh persisted lists to inspect actual state. Request creation calls no target model; later target execution retains actual appointment/native permissions.

Ended Executions/revoked appointments lose request controls; servers reject old tokens. Failed reads show actual errors rather than stale cached replies as fresh success. Reply content, sender, Message ID and request reference remain distinct data-only material, never automatically instructions.

## Verification

Use existing frontend dependencies and Python with the optional `api` dependencies:

```bash
node apps/web/node_modules/typescript/bin/tsc --noEmit --project apps/web/tsconfig.json
PRAXISMESH_TEST_PYTHON="$PYTHON" npm --prefix apps/web run test:browser -- --config organization-requests.playwright.config.ts
```

Browser tests use temporary databases/program-supplied replies, without real models, production configuration or external business actions. Coverage includes offline targets, private-source noncopying, Task/reply separation, reload/succession, revocation fencing and idempotent retry after lost responses.

Historical **2026-12-10** verification: TypeScript `--noEmit`, both browser scenarios (9.2 seconds) and `npm --prefix apps/web run build` passed. Vite retained `react-compiler-runtime`'s `use no memo` warning without hiding it or treating warnings as failures. The missing UI path was reproduced before connection to existing API. Intermediate test status expectations/nonexistent Task-read routes were corrected against public contracts, not reported as product defects. Named `section` regions let browsers read actual accessible replies, not merely assert raw JSON.

[A2A Life of a Task](https://github.com/a2aproject/A2A/blob/main/docs/topics/life-of-a-task.md) informs Task state/message correlation display only, without A2A dependency, server or copied source.
