# SmartClean

普通临时目录使用有界元数据规则，trash 为原子可恢复隔离，archive 为根内版本目录；新未知目录局部扣留，批准结构后重新预览。权限由 Resource 决定，不由 policy 推导。同盘移动不释放空间，恢复不覆盖冲突。

`mach plugin schema smart-clean` 查看当前字段；`mach plan ID` → `mach run ID --apply` → `mach task undo RUN_ID --resource ID`。需要 trash 或 archive+write，撤销另需 restore。现役 T-C 策略独立读取原 JSON，仍由成熟 systemd 受限入口执行；其永久删除不可用普通 undo 恢复。
