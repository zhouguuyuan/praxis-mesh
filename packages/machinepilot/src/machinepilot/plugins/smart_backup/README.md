# SmartBackup

复用 restic：init、operate、snapshots、check、restore、retain。源只读，备份目标与恢复父目录需分别在明确的 read_paths/write_paths 内，目标挂载父目录必须已存在。密码只引用 password_env 或受限 password_file，不写入策略正文。

`mach plugin schema smart-backup` 查看字段，`mach run ID --action check --apply` 使用同一执行器。restore 仅恢复到尚不存在的新目录，可用 snapshot_id 选择历史快照；不覆盖原数据。SQLite 使用在线 backup，未知数据库一致性拒绝猜测；retain/prune 另需永久删除许可。依赖缺失显示不可用，不自动配置云仓库。
