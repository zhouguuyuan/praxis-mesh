# Public-source preparation

**PraxisMesh** targets [`zhouguuyuan/praxis-mesh`](https://github.com/zhouguuyuan/praxis-mesh). Owned source uses root [MIT](../LICENSE); [third-party notices](../THIRD_PARTY_NOTICES.md) preserve separate copyrights/licenses. Source preparation, upload and release are separate outcomes.

## Naming and compatibility

| Surface | Choice |
| --- | --- |
| Product/docs | PraxisMesh |
| GitHub repository | `praxis-mesh` |
| Local `origin` | `git@github.com:zhouguuyuan/praxis-mesh.git` |
| Installed CLI | `praxismesh` |
| Import/sole CLI | `praxismesh`; legacy `agentos` removed |
| Distribution | `praxismesh`, not an alias to the old package |
| State/environment | `PRAXISMESH_DATA_HOME` or XDG `praxismesh/`; old state/installations never automatically move |

Active checkout directories may retain `AgentOS`; directory names are not product/remote identities. Do not move source used by other sessions or rename deployed state merely for branding. Fresh clones can use `praxis-mesh/`.

On 2026-12-10 initial GitHub checks could not resolve old `zhouguuyuan/AgentOS`; the target returned 404. That was not reported as rename success. Maintainer authorization subsequently created public [zhouguuyuan/praxis-mesh](https://github.com/zhouguuyuan/praxis-mesh), a new repository rather than renaming an inaccessible old one. Upload/default branch/CI require actual independent evidence. This preparation publishes no package index or production migration.

## One offline check

Run at the full source repository root:

```bash
python3 -I tools/check_public_source.py --history
```

The Python/Git-only tool checks:

- Tracked and nonignored candidate files, including uncommitted new modules, without adding ignored local state.
- Paths/unique blobs across commits reachable from all local refs, not just HEAD. Shallow clones cannot establish history acceptance.
- Common GitHub/Provider/AWS key patterns, private-key headers, credential URLs and explicit deployment/account/state/local-config paths.
- Symlinks, external gitlinks and over-budget files block; links are never followed into installations and unscanned content never passes.

Output contains positions/rules/counts only, never matching secrets. No network, project-code execution, staging, deletion, commit or upload occurs. Exit 0 passes that bounded scope; 1 flags candidates; 2 means incomplete scan. Three exact synthetic local URLs are allowed only in designated tests, not blanket secret exemptions.

**This bounded preflight is not comprehensive secret detection, business-data classification or legal license review.** Unmatched credentials, personal/author information, business facts and service terms still need scoped review. Do not claim independent scanner acceptance when none ran. Historical secrets need revocation and a separate maintainer history decision, not merely current-file deletion/.gitignore. Never automatically rewrite/discard user history.

The first GitHub CI job uses full checkout/the same checker and independent tests, without production credentials/models. Workflow existence is not a passing run. Postupload CI cannot retract exposed secrets, replace local preupload checks or prove server push protection enabled.

## Public-source boundaries

- Include owned `praxismesh/`, `apps/web/`, tests/docs and marketplace `praxismesh/plugins/index.json`. [Independent MIT Orchestra](https://github.com/zhouguuyuan/orchestra) is not bundled. Platform depends on no legacy framework/commands or automatic installation/artifact takeover.
- Exclude live/candidate Provider configuration, auth, weights, sessions, ledgers, runtime logs, business data, downloaded source trees, builds and machine environments.
- `.gitignore` constrains future default adds; already-tracked ignored secrets still need checking/removal decisions.
- Preserve uncommitted code, artifacts and genuine copyrights. No `git clean`, `reset --hard`, repository recreation or blanket `git add -A` substitutes for scope decisions.
- Build workbench from source. Precompiled Web/wheel/sdist/images retain bundled dependencies' actual LICENSE/NOTICE. Root MIT does not relicense libraries, weights or services.
- This remains development software. Synthetic Runtime/unit/local-process tests prove neither model quality, production compatibility nor complete target architecture.

## Local verification before upload

Measure current resources and run heavy jobs serially, tests in batches of at most three files. A directly relevant batch:

```bash
python3 -m pytest tests/test_public_source.py tests/test_web_assets_package.py -q
```

Reuse valid targeted results elsewhere; reopen only changed scope/actual failures. Missing Ruff/tools remain explicitly unrun, never fabricated green.

## GitHub Actions release builds: downloadable artifacts only

[`.github/workflows/build.yml`](../.github/workflows/build.yml) builds workbench-bearing wheel/sdist and uploads `dist/*` as downloadable Actions artifacts. Node `22.12.0` follows frontend package/lock minimum requirements. Retain the complete build order:

```bash
npm --prefix apps/web ci
npm --prefix apps/web run build
python3 -I tools/prepare_web.py --dist apps/web/dist --package-root praxismesh
python -m build
```

`prepare_web.py` copies built `apps/web/dist` into `praxismesh/_web/` with third-party licenses. `_web/` is untracked build intermediate. Outside-checkout wheel installation checks isolated CLI plus actual `importlib.resources` presence of `_web/index.html` and assets, not source grep.

`Development Status :: 3 - Alpha` remains. Bundled UI proves packaging/static resources only, not quality, compatibility, all platforms or release readiness. This workflow publishes no PyPI/GitHub Release or service deployment; maintainers separately authorize those actions.

## From preparation to publication

Each step requires actual evidence; changing origin proves none completed:

1. Resolve concurrent edits and select release source. Review staged diff, untracked files/history for secrets/business data/unknown provenance, retaining genuine human authors.
2. Target-test and commit selected content only. This page grants no blanket authority to commit current changes or overwrite others' work.
3. With explicit public-release approval, verify GitHub account/remote. Rename an actually accessible administered old repository to preserve Issues/Stars/history; otherwise diagnose, never pretend it was renamed.
4. After explicit repository creation/visibility approval, upload checked commits. Verify default branch, public access and CI separately; server errors are not success.
5. Public GitHub source, GitHub Release, PyPI/npm, domain purchase and production migration are distinct; later actions do not execute automatically.

MIT is selected, but publication must retain original licenses/copyrights/user privacy/native permissions. Published content may be cached/cloned; deletion cannot guarantee retraction.

## References

- [GitHub licensing](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/licensing-a-repository): standard root MIT text, separate third-party notices, not README badges as licenses.
- [GitHub renaming](https://docs.github.com/en/repositories/creating-and-managing-repositories/renaming-a-repository): actual remote rename differs from local remote set-url; redirects do not synchronize local addresses.
- [GitHub OSPO release guidance](https://github.com/github/github-ospo/blob/main/policies/releasing.md): source, privacy, licensing/contribution preparation, without copied corporate approval bureaucracy or another formal release system.
