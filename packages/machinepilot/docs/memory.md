# Linux 内存与外置交换区

## 先启用不依赖 USB 的优化

在有交互式终端的 Linux 主机上，从可信的本地安装运行：

```sh
mach memory status
sudo "$(command -v mach)" memory install
mach memory status
```

首次安装保存当前内核值，写入系统级 oneshot 服务和 sysctl 配置，立即应用并在启动时重新应用。服务以 `python3 -I` 运行固定的 root 副本，不以 root 常驻。默认不登记外置盘，不重建现有 swap。检查 `enabled=Y`、`compressor=zstd`、池上限 25%、`mglru_min_ttl_ms=1000`、`vm.watermark_scale_factor=125` 和 `vm.page-cluster=0`。缺失的内核接口会报告 `degraded`，不能只看 `installed`。

zswap 只影响后续换出的页，不会主动读回现有 swap。它以 CPU 和部分内存换取较少的磁盘访问。MGLRU 最小驻留时间在内存严重不足时可能让 OOM 提早发生。比较相似负载下的多次换页速率、PSI 和应用延迟；不要为清零读数执行 `swapoff -a`。`smart-health` 只观察、建议，不结束进程。

`smart-clean` 的 `system_tmp` 仅接受 `/tmp`、保留至少 3 天，需显式启用。只处理当前用户的顶层普通文件或目录，保留含仓库、受保护名称、嵌套挂载、活动引用等条目。启用时清理服务需要看见宿主 `/tmp`。预览已登记的示例策略用 `mach clean request system-tmp`。若活动预检不可读，查看 `journalctl --user -u mach-clean-activity.service -n 12`，正常关闭占用程序再试，不绕过检查。

## NTFS 数据盘异常时

遇到 dirty、MFT/MFTMirr 不一致、断连或读错误时，停止备份写入、挂载、分区和 swap 操作。先保证供电及连接稳定；有物理损坏迹象且数据不可替代时停止通电尝试并寻求专业恢复。分区表导出不是数据备份。只读 `ntfsfix -n` 即便输出 `Correcting ... OK`，也没有实际修改。

1. 用 `lsblk -b -o NAME,SIZE,TYPE,TRAN,MODEL,SERIAL,FSTYPE,UUID,PARTUUID,MOUNTPOINTS` 确认源分区未挂载，按序列号和 UUID 双重定位。使用另一块健康存储，不能用源盘上的空闲位置、同一不稳定硬盘盒或根分区的挂载点空目录。每份原始镜像至少预留源**分区**容量；不支持写时复制时需两份容量及余量。
2. 可使用 GNU ddrescue（Ubuntu 包 `gddrescue`）先救援为普通分区镜像，并保留 mapfile。下面仅示范执行顺序，先设置 `src` 为已确认的 `/dev/disk/by-id/...-partN`，`dst` 为实际挂载的独立救援盘根目录。先人工核对 `findmnt` 与 `df`，确认源与目标不在同一盘上。不要把目标设为块设备。

```sh
findmnt -M "$dst"
df -B1 "$dst"
lsblk -b -s -o PATH,TYPE,SERIAL,UUID,SIZE,MOUNTPOINTS "$src"
```

```sh
# 仅在上述核验通过后运行。新建私有目录，绝不覆盖已有镜像。
(
  set -eu
  umask 077
  test -b "$src" && mountpoint -q "$dst" || exit 1
  dir=$(mktemp -d "$dst/rescue.XXXXXXXX")
  printf '救援目录：%s\n' "$dir"
  touch "$dir/master.img" "$dir/master.map"
  sudo ddrescue -n "$src" "$dir/master.img" "$dir/master.map"
  ddrescuelog -D "$dir/master.map"
  test "$(stat -c %s "$dir/master.img")" = "$(sudo blockdev --getsize64 "$src")"
  chmod 400 "$dir/master.img"
  mach memory repair-copy "$dir/master.img"
)
```

3. 有未读取区域或设备错误就停下，保留镜像和 mapfile，不在原盘尝试修复。`repair-copy` 不接受 root、块设备、符号链接或整盘分区表镜像。它针对已复现的第 3 条 MFT 镜像差异，先预演，再在独立目录建立工作副本并仅对副本运行 `ntfsfix`。原始文件和原盘不被修复命令写入。`ntfsfix` 不能代替 Windows `chkdsk`，也不验证用户文件。镜像应放在可信、本地、仅自己可写的目录中。
4. `degraded` 不是修复完成。若提示检查，先保留原始镜像，在可供 Windows 访问的恢复副本上核对盘符，运行管理员命令 `chkdsk X: /f`，按工具提示完成重启和复查。对恢复出的 restic 仓库运行 `restic -r <仓库路径> check --read-data` 并验证抽样恢复。不要把工作副本直接写回原盘。

## 可选：已建好的低优先级 USB swap

不建议将唯一备份盘或有掉线记录的 USB 链路用于 swap。掉线可能导致数据页丢失、进程崩溃或系统挂起。未加密的 swap 可能保留敏感数据。优先使用独立、可靠的交换设备。若日后要从 NTFS 中划出 32 GiB，须先有可恢复的独立备份、稳定的硬件、健康卷和通过的离线缩容预演。分区操作另行核对；MachinePilot 不缩容、不格式化、不会按卷标自动认领设备。

先用 `swapon --show` 检查内置交换区。优先级数字越大越先使用。[Linux 7.0 的默认优先级](https://github.com/torvalds/linux/blob/v7.0/mm/swapfile.c)是 `-1`，不能靠接入顺序区分主次；同级可能让机械盘参与日常换页。若内置交换区仍为负优先级，先备份 `/etc/fstab`，只在已有内置 swap 条目的选项中加入 `pri=100`（保留其他选项，勿重复添加条目）。例如：

```fstab
/swap.img none swap sw,pri=100 0 0
```

`systemctl daemon-reload` 只更新配置，不改变在线交换区的优先级。等下次正常开机，确认 `swapon --show` 中内置优先级已为 `100`；不要为切换优先级强行停用繁忙的内置 swap。USB swap 只由 MachinePilot 管理，不另写入 fstab。

从 `lsblk` 取新 **swap 分区**的 UUID 与父盘序列号，不能用数据卷的 UUID：

```sh
sudo "$(command -v mach)" memory install --usb-swap-uuid "$swap_uuid" --confirm-serial "$disk_serial"
swapon --show
```

开机发现已登记分区才尝试启用；未插盘时跳过。热插入后用 `sudo "$(command -v mach)" memory attach`。每次核对传输类型、分区、序列号、UUID、PARTUUID 和 swap 签名。未找到已启用的内置交换区或其优先级仍为负时拒绝新接入。用 `swapon --show` 确认 USB 的 `PRIO` 严格低于所有内置交换区（例如 `-1` 对 `100`）。若已在线但同级，程序会报错，不会擅自停用。

拔出前执行 `sudo "$(command -v mach)" memory detach`，检查 `swapon --show`，还须等待备份等写入结束并安全卸载同盒全部文件系统。停用失败时不要拔盘。`detach` 保留登记，下一次开机仍会尝试接入。

回滚：在已登记的交换盘仍连接时运行 `sudo "$(command -v mach)" memory uninstall`，恢复首次记录的值并移除托管文件。若升级后源码和原安装版本不一致，请使用原安装的 `sudo /usr/bin/python3 -I /usr/local/libexec/machinepilot-memory uninstall`。不删除分区或用户数据。`/etc/fstab` 不由本工具改写；如需恢复内置优先级，卸载后只还原对应选项，勿覆盖后续挂载变更，待正常重启生效。

依据：[内核 zswap 文档](https://docs.kernel.org/admin-guide/mm/zswap.html)、[swapon](https://man7.org/linux/man-pages/man8/swapon.8.html)、[GNU ddrescue](https://www.gnu.org/software/ddrescue/manual/ddrescue_manual.html)、[ntfsfix](https://manpages.ubuntu.com/manpages/noble/man8/ntfsfix.8.html)、[chkdsk](https://learn.microsoft.com/windows-server/administration/windows-commands/chkdsk)。这些系统工具以外部命令调用，不捆绑或复制其实现。