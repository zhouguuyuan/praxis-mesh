# Naming and release identity

Bounded public research on **2026-12-10** found **AgentOS is not unique: do not claim ownership of the generic name or treat namesake projects as this project's release channels.** This is engineering research, not legal trademark advice or package-name availability proof.

## Independent existing projects

These are their respective upstreams, with no established organizational/copyright/distribution relationship to this repository:

- [SapienXai/AgentOS](https://github.com/SapienXai/AgentOS): OpenClaw-based work/Agent operations layer, partially overlapping positioning and substantial namesake confusion risk.
- [framerslab/agentos](https://github.com/framerslab/agentos): TypeScript Agent framework; its npm package/docs/trademarks are not this project's property.
- [open-agentos/agentos](https://github.com/open-agentos/agentos): GitHub Issues/Actions multi-Agent orchestration with different protocols/boundaries.
- [dongowu/agentos](https://github.com/dongowu/agentos): Go control-plane/Rust runtime platform, not this repository's upstream/dependency.

These establish public namesakes, not exhaustive name/regional-trademark/product research. No branding, icons or source were copied.

## Current engineering choice

- On 2026-12-10 the user selected **PraxisMesh**, superseding the earlier AgentOS product name. Historical bounded research above is not PraxisMesh naming/trademark clearance.
- On 2026-12-11 the user chose formal renaming/removal of old interfaces: distribution/import/sole CLI `praxismesh`, no `agentos` alias, `.praxismesh.toml` project config, `PRAXISMESH_DATA_HOME` or XDG `praxismesh/` state. Old configuration/data/installations do not automatically move. The same day, legacy source/entry points were removed at user request; independent gateway contracts remain. Versioned persistent schema IDs do not change merely because old source was deleted.
- Use isolated venvs/pipx alongside namesake CLIs. Install order cannot reliably distinguish identical imports in one environment.
- GitHub target is [`zhouguuyuan/praxis-mesh`](https://github.com/zhouguuyuan/praxis-mesh); local origin was updated to `git@github.com:zhouguuyuan/praxis-mesh.git`. Old `zhouguuyuan/AgentOS` is not the target identity. Active checkout directories are not forcibly moved, protecting sessions/tool paths.
- Initial 2026-12-10 checks could not resolve the old repository and returned `404` for the new one. With explicit maintainer authorization, GitHub subsequently created public [`zhouguuyuan/praxis-mesh`](https://github.com/zhouguuyuan/praxis-mesh). This created the selected identity; it does not claim remote renaming of an inaccessible old repository. See [public-source preparation](PUBLISHING.md); uploads, accessibility and CI need separate verification.
- No PyPI/npm package, domain reservation or trademark registration search was completed in this assessment. GitHub creation does not establish package availability, trademark clearance, passing CI or a formal release.

The user selected the product name. Domain purchase, trademark registration, entry-point/data migration and package-index publication remain separate maintainer decisions, not automatic rename authority. Root MIT licenses owned code, not other projects' names/trademarks/services.
