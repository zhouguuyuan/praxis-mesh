# SmartGit

新 Resource 的 review 通过独立 Runtime/provider 审查有界 diff，输入和所选 Runtime/provider 不变则跳过。需要 read_content+ai，联网 Harness 另需 network；linked worktree 需单独授权主仓库 `.git` 的 read_paths。

`mach plugin schema smart-git` 查看策略。写维护使用成熟领域入口 `mach git init` 生成/检查策略，再逐仓明确授权；统一控制台显示和调用同一 `git:owner/repo`，保留原角色沙箱、Python 3.15、冻结、预算、发布权限与验证契约，不进入第二套调度。新 YAML 资源的 maintain 委托契约尚未实现，预览明确 blocked；不能复制领域策略、忽略所选 Runtime，或把只读 Harness 当作已支持写维护。
