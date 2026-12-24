# SmartOrganizer

确定性规则优先，有界遍历元数据/MIME；未知项可按 classify_unknown 请求已授权 Runtime。模型只提出根内相对移动，正文需另授 read_content。受控 no-replace 原子移动、候选身份复核和持久撤销；冲突/越界/变化保留原位，不跨盘复制再删。

需要 write，撤销另需 restore；AI 分类另需 ai，联网 Runtime 另需 network。`mach plugin schema smart-organizer` → `mach plan ID` → `mach run ID --apply` → `mach task undo RUN_ID --resource ID`。同一未知输入/Runtime 的已尝试分类结果缓存，失败不每 tick 重放。
