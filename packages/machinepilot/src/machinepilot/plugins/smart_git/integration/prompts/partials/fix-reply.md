回复以 `## Must fix` 开始，保持评审原编号，每项写 `N. adopted — 实际修改` 或 `N. rejected — 原因`；无项写 none。随后 `## Nits`，保留原 path:line，逐项写 `- path:line adopted — 修改` 或 `- path:line rejected — 原因`，无项写 none。

随后 `## Design findings`；反馈没有 Open design findings 时写 none，否则按原 ID 写 `D<r>.<n>. adopted — 修改` 或 `D<r>.<n>. rejected — 原因`。补充回应其他范围内请求及实际测试／未测试状态。

最后写 `## {{CHECKS_HEADING}}`，列出修复后整个 PR 仍需真实核验的必要检查，或 none；保留仍适用的旧检查，不能省略该节，不能把列出检查视为完成。基线使用宿主 base note 指定的真实引用，不假定叫 origin/main。
