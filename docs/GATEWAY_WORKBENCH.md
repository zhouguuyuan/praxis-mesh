# Workbench models and gateway

Gateway shows actual running pools, calls and quotas, with graphical Super/Sub **candidate membership/order** editing. Requirement advice lives in advanced settings at the bottom rather than a separate page.

## Connect and use

```bash
praxismesh serve --port 8766 --gateway-url http://127.0.0.1:8000 --open-browser
```

Open the launcher's one-time-ticket URL; a fresh tab at the ordinary URL is not authenticated. `praxismesh open` reopens authenticated access. Exchange clears tickets from the address bar; platform credentials never go to the gateway.

1. Open Gateway to inspect running pool members.
2. Manage Super/Sub: add existing gateway targets, remove members or reorder them.
3. Save Super/Sub candidates. Only confirmation that candidates were saved while running configuration remains unchanged establishes save success.
4. Actual pool changes still require validation/application through the gateway's existing release flow. UI never silently publishes, restarts or calls models.

Gateway producer requires at least one pool member. `native_session`-only targets serve Super; targets also declaring `native_task` can serve Sub. UI filters actual public capabilities, not model-name guesses. Gateway retains target authentication, Provider registration and native session launch; this page collects no credentials and proves none of those validated.

Mixed instances may use unified `model_pools` for Sub and HTTP `model_aliases` for Super. UI retains actual membership/format: compatible HTTP pools save Provider/Model and offer HTTP members only; unified pools save target IDs, without treating historical display IDs as registered targets or automatically migrating configuration.

On version conflict, refresh configuration and review retained unsaved member edits before saving. Never automatically replay writes. After timeout/incompatible responses, refresh actual candidate state rather than infer the server wrote nothing.

## Data and status

- **Model pools**: running snapshots and candidates display separately as Super/Sub; stable historical routing IDs `agentos-superior`/`agentos-subordinate` remain compatible.
- **Quota sources**: retain official/local-ledger/unavailable states and freshness. Missing readings stay unknown, not zero or sufficient placeholders.
- **Call attempts**: current and up to ten recent attempts; successful calls no longer show unknown error categories. Accounts, prompts and project content stay hidden.
- **Reported usage**: collapsed token readings distinguish partial from unreported; they establish neither complete cost nor Task acceptance.

Without `--gateway-url`, no gateway request occurs: show unconfigured, not offline. Accept only local HTTP(S) root addresses, without userinfo, subpaths, queries, fragments or redirects. The flag starts no gateway, reads no configuration/credentials/ledger and changes no running-instance launch arguments.

## API and security boundaries

| Platform endpoint | Fixed upstream | Behavior |
| --- | --- | --- |
| `GET /api/gateway` | `GET /admin/health`, `GET /admin/model-config`, `GET /admin/quota` | Three independent read sources; one failure does not erase others |
| `GET /api/gateway/pools` | `GET /admin/model-config` | Management reads candidates, running pools, public targets and CAS revision |
| `PUT /api/gateway/pools` | `PUT /admin/model-config/pools` | Replace one Super/Sub pool's ordered target IDs with current revision |

Original `GET /api/gateway` still rejects writes and is no arbitrary proxy. New writes retain platform identity/Host/Origin checks and send pool name, target IDs and revision only, never platform Bearer/cookie. Reads cap at 1 MiB with short timeouts; candidate saves allow existing isolated-loader execution time, without retry. Public projections omit raw YAML, accounts, keys, auth references and upstream error bodies.

No automatic quota polling, account refresh, new channels, account switches or paid fallback. Additional upstream authentication fails explicitly, without importing installed credentials.

## Verification and rollback

`tests/test_gateway_management.py` covers projection, errors, conflicts, authorization and credential nonforwarding. HTTP contract tests require no installed plugin implementation:

```bash
python -m pip install -e '.[api,dev]'
python -m pytest tests/test_gateway_management.py tests/test_gateway_view.py -q
```

Actual cross-repository candidate-store tests moved to the [independent plugin repository](https://github.com/zhouguuyuan/orchestra), `tests/test_platform_pool_store.py`. Its CI installs trusted platform dependencies, rather than platform CI implicitly bundling plugins.

Browser `apps/web/tests/usability.spec.ts` covers membership/order, conflict recovery, native-target filtering and narrow layouts using temporary configuration/synthetic targets, not actual Provider authentication, account quota or task success.

Discard unsaved edits directly; restore saved candidates by explicitly saving original members/order. UI never changes running configuration, so it performs no hidden running-pool rollback. Code rollback follows existing instance releases; never overwrite new business writes with old databases.

HTTP consumes optional independent Orchestra's existing `orchestra/{app,model_management,targets}.py` producers/CAS/loader, without importing plugin implementation or duplicating configuration truth.
