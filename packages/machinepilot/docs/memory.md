# Linux 内存与外置交换区

## 先启用不依赖 USB 的优化

在有交互式终端的 Linux 主机上，从可信的本地安装运行：

```sh
mach memory status
sudo "$(command -v mach)" memory install
mach memory status
```

首次安装保存当前内核值，写入系统级 oneshot 服务和 sysctl 配置，立即应用并在启动时重新应用。服务以 `python3 -I` 运行固定的 root 副本，不以 root 常驻。默认不登记外置盘，不重建现有 swap。检查 `enabled=Y`、`compressor=zstd`、池上限 25%、`mglru_min_ttl_ms=1000`、`vm.watermark_scale_factor=125` 和 `vm.page-cluster=0`。缺失的内核接口会报告 `degraded`，不能只看 `installed`。

已安装 `dd8ec0c`、`e2b53ce` 或当前版时，使用 `sudo "$(command -v mach)" memory upgrade`。升级核对托管文件，保存新增参数的原值并立即应用；不重启服务、不切换在线 swap。版本或配置不匹配会拒绝覆盖。回滚见文末。

- [透明大页](https://docs.kernel.org/admin-guide/mm/transhuge.html)整理从同步 `madvise` 改为 `defer`，让后台线程处理大页分配失败；原为 `never` 时保留。不会禁用大页，代价可能是后台 CPU 开销增加、即时大页命中减少。
- [`vm.watermark_boost_factor`](https://docs.kernel.org/admin-guide/sysctl/vm.html#watermark-boost-factor) 设为 `2500`，把碎片化附加回收上限从默认高水位的 150% 降至 25%（内核有最小页块限制），不改变基础水位。目的是减少反复回收，不是预留或释放固定比例的 RAM；高阶分配可能更难成功。
- zswap 只影响后续换出的页，不会主动读回现有 swap。它以 CPU 和部分内存换取较少的磁盘访问。MGLRU 最小驻留时间在内存严重不足时可能让 OOM 提早发生。不要为清零读数执行 `swapoff -a` 或清空系统缓存。

### 区分内存紧张和磁盘慢

运行 `mach memory status --seconds 10`（1–60 秒）。在相似负载下比较多次读数和应用延迟，不能用重启后空闲的读数证明优化效果。

- `memory_available_bytes` 包括可回收缓存。`top_memory` 按进程名汇总匿名驻留和换出字节，单列 pipx Pyright 包装器下的 Node 子进程；不采集命令行。共享匿名页可能重复计数，不能视为独占内存或可释放量。
- `swap_rate` 分开报告磁盘换页、zswap 逻辑页吞吐和回写，以及已登记 USB 分区的实际读写（MB/s，缺失为 `null`）。这些指标有重叠，不相加。若 `pressure.some` 持续高、压缩池频繁换入换出但 USB 很闲，优先减少重复索引、并行构建等同时驻留的任务，而非再扩充 swap。
- `direct_scan_mb_per_second` 是直接回收扫描量，不是实际释放量。`compact_stalls_per_second` 和 `compact_fails_per_second` 记录内存整理的停顿与失败次数，不代表时长。`smart-health` 只观察、建议，不结束进程。

`smart-clean` 的 `system_tmp` 仅接受 `/tmp`、保留至少 3 天，需显式启用。只处理当前用户的顶层普通文件或目录，保留含仓库、受保护名称、嵌套挂载、活动引用等条目。启用时清理服务需要看见宿主 `/tmp`。预览已登记的示例策略用 `mach clean request system-tmp`。若活动预检不可读，查看 `journalctl --user -u mach-clean-activity.service -n 12`，正常关闭占用程序再试，不绕过检查。

每分钟的 `mach clean dispatch` 不再构建整套子命令解析器，也不加载无关的 SQLite 和 UUID 模块。仍先取独占锁、处理手动请求，再判断定时策略。`system_tmp` 按整组最新修改时间判定：顶层未到期就直接保留，不再遍历或列出内部的保护原因；顶层已到期仍须核对后代。每组 50,000 项预算包含待扫描项，超限保留整组，不做部分删除。

`directory` 策略在交给 `systemd-tmpfiles` 前用 [scandir](https://docs.python.org/3/library/os.html#os.scandir) 单遍生成保护规则。顶层匹配和后代排除共用原有的 20 万项、40 秒预算，不缓存整层文件名。仍逐项读取不跟随链接的元数据，遇到不可读条目或待进入目录被换成符号链接时保留整项。用 `python -m pytest tests/smart_clean/test_native_scan.py` 验证，无需启动实际清理服务。

`claude_sessions` 仍逐组扫描并按整组最新时间排序。未过期、活动或固定保留的会话只留下排序信息，不让逐文件记录一直占用内存；这些会话仍参与 `min_keep` 排名。可能删除的组保留完整身份记录，执行前仍复查活动引用和文件身份。此优化无需配置，回退引擎改动即可撤销。用 `.venv/bin/python -m pytest -q tests/smart_clean/test_session_memory.py` 在临时目录验证记录释放和候选一致性。

## 让后台维护避开内存高压期

已部署 `mach-clean-cleanup.timer` 和 `mach-git.timer` 的 Linux 桌面可选用原生 [systemd 压力条件](https://www.freedesktop.org/software/systemd/man/latest/systemd.unit.html#ConditionMemoryPressure=)。不需要常驻进程或 sudo。先确认系统支持 PSI、`systemctl edit --stdin --drop-in`，且目标服务没有同名自定义文件。在仓库根目录执行：

```sh
systemctl --user edit --stdin --drop-in=60-machinepilot-memory.conf \
  mach-clean-cleanup.service mach-git.service < examples/systemd/60-machinepilot-memory.conf
systemd-analyze --user verify mach-clean-cleanup.service mach-git.service
systemctl --user show mach-clean-cleanup.service mach-git.service -p DropInPaths -p ConditionResult -p ConditionTimestamp
```

系统在这两个服务每次启动前检查整机内存 PSI，优先使用 `full avg60`（缺少 full 时用 some）。高于 5% 就跳过，清理和 Git 维护分别等下个分钟和半小时定时点再判断；持续高压时可能连续跳过。不是内存占用率，也不是任务完成标记。`ConditionResult` 需结合本次触发时间查看。不会暂停已启动的任务，不改变备份、健康监控、直接 CLI 操作或 swap。

Git 维护还会在 `ExecStartPre` 遍历目录和索引，在内存压力不高时也可能与换页争抢磁盘。可选地只为 `mach-git.service` 增加 [I/O PSI](https://docs.kernel.org/accounting/psi.html) 条件。先确认 `systemd-analyze --user condition 'ConditionIOPressure=10%/1min'` 能识别条件且没有同名自定义文件：

```sh
systemctl --user edit --stdin --drop-in=61-machinepilot-git-io.conf \
  mach-git.service < examples/systemd/61-machinepilot-git-io.conf
systemd-analyze --user verify mach-git.service
systemctl --user show mach-git.service -p DropInPaths -p ConditionResult -p ConditionTimestamp
```

两个条件均通过才会启动。10% 是本例选择的避让阈值，指整机过去一分钟的 I/O 停顿压力，不是磁盘占用率，也不指向某一块盘。超过阈值连仓库发现也会跳过，等下个定时点再判断。若长期跳过，可单独撤销 I/O 条件。此设置不改变直接执行 `mach git run` 的行为。

**自动清理按策略避让 I/O 高压。** `mach-clean-cleanup.timer` 触发的 `dispatch` 先在锁内处理手动请求；没有请求时，才在每条启用且到期的策略开始前读取 `/proc/pressure/io`。若 `full avg60` 超过 10%，本次到此为止，日志中第一条未启动的策略显示 `deferred / io_pressure` 和读数。未执行的策略不写历史、不更新 `last_apply`、不退休；已执行的结果和失败退出码照常保留。后续每分钟按原日历重新判断，持续高压可以连续延期，跨过日历窗口不会补跑。不会暂停已启动的任务，也不会减少单项内部的引用检查。

此检查随代码生效，不要给整个清理服务套用 Git 的 `61`，否则连手动请求也会被挡住。未收到 [systemd 的定时触发标记](https://www.freedesktop.org/software/systemd/man/latest/systemd.exec.html#%24TRIGGER_UNIT)、PSI 不可用或读数无效时沿用原调度；上面的服务级内存条件仍然独立生效。用 `journalctl --user -u mach-clean-cleanup.service -g io_pressure` 查看延期，隔离回归用 `.venv/bin/python -m pytest -q tests/smart_clean/test_management.py -k 'dispatch or timer_io or io_pressure or timer_rechecks'`。撤销仅需回退该调度代码改动，不改登记表或系统参数。

即使 PSI 未超限，长时间清理也可能正在读取大量文件。可让 Git 服务通过 [After=](https://www.freedesktop.org/software/systemd/man/latest/systemd.unit.html#Before=) 等待已排队或正在启动的清理调度、领域维护及预览。它们是 `Type=oneshot`，启动阶段持续到命令结束。此设置只排序，不拉起清理，不要求清理成功。Git 已启动后才出现的清理仍可并行，不是双向互斥。

```sh
systemctl --user edit --stdin --drop-in=62-machinepilot-git-order.conf \
  mach-git.service < examples/systemd/62-machinepilot-git-order.conf
systemd-analyze --user verify mach-git.service
systemctl --user show mach-git.service -p After -p Requires -p Wants
```

检查 `mach-clean-*` 仅出现在 `After`，不由本配置添加到 `Requires` 或 `Wants`。若不希望 Git 等待长预览，单独撤销 `62` 即可。

撤销时只移除与示例一致的文件，保留其他覆盖配置：

```sh
for unit in mach-clean-cleanup.service mach-git.service; do
  file="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/$unit.d/60-machinepilot-memory.conf"
  cmp examples/systemd/60-machinepilot-memory.conf "$file" && rm -- "$file"
done
for name in 61-machinepilot-git-io.conf 62-machinepilot-git-order.conf; do
  file="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/mach-git.service.d/$name"
  if [ -f "$file" ]; then
    cmp "examples/systemd/$name" "$file" && rm -- "$file"
  fi
done
systemctl --user daemon-reload
```

### 限制领域维护的内部并发

仅当 `mach-clean-crypto-maintenance.service` 和对应预览由 MachinePilot 托管、`CPUQuota=100%`，且没有同名覆盖或已有 `GIT_CONFIG_*`、`OPENBLAS_NUM_THREADS` 注入时使用。检查用户管理器、服务及其 `EnvironmentFile` 的配置，已有设置勿覆盖，尤其不要重置现有 `GIT_CONFIG_COUNT`。

`63` 用 [Git 进程级配置](https://git-scm.com/docs/git-config#ENVIRONMENT) 将这两个服务里的 `git grep` 限为两线程，减少反复查引用时的并行缓冲；[OpenBLAS](https://github.com/OpenMathLib/OpenBLAS#setting-the-number-of-threads-using-environment-variables) 仅用一个线程。不改 Git 全局设置，不缓存引用，也不跳过删除前复核。只对下次启动生效，不要为验证重启清理。

```sh
name=63-machinepilot-maintenance-threads.conf
systemctl --user edit --stdin --drop-in="$name" mach-clean-crypto-maintenance.service \
  mach-clean-crypto-maintenance-preview.service < "examples/systemd/$name"
systemd-analyze --user verify mach-clean-crypto-maintenance.service mach-clean-crypto-maintenance-preview.service
python -m pytest tests/smart_clean/test_maintenance_threads.py
```

撤销只移除与示例相同的覆盖，下一次服务启动恢复原设置：

```sh
name=63-machinepilot-maintenance-threads.conf
for unit in mach-clean-crypto-maintenance.service mach-clean-crypto-maintenance-preview.service; do
  file="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/$unit.d/$name"
  cmp "examples/systemd/$name" "$file" && rm -- "$file"
done
systemctl --user daemon-reload
```

### 让领域维护释放临时大缓冲

可选的 `64` 只给上述维护和预览单元设置 [glibc 的 mmap 分配阈值](https://sourceware.org/glibc/manual/latest/html_node/Memory-Allocation-Tunables.html)。固定 256 KiB 会关闭阈值自适应，让临时大块分配更容易在释放时归还系统，减少与文件缓存争用的匿名内存。不是进程内存上限，也不会释放仍在使用的对象。它会影响同一服务派生的子进程，可能增加映射次数和轻微缺页；不改 `MemoryHigh`、`MemoryMax`、交换优先级或引用复核逻辑。

只用于 glibc 主机。先检查用户管理器、单元和 `EnvironmentFile`，若已有 `MALLOC_*`、`GLIBC_TUNABLES`、`LD_PRELOAD`、其他分配器设置或同名覆盖，勿直接叠加。先用下列回归检查加载器是否识别阈值（跳过不算通过）和引用结果一致性：

```sh
.venv/bin/python -m pytest -q -rs tests/smart_clean/test_maintenance_threads.py
name=64-machinepilot-maintenance-allocator.conf
systemctl --user edit --stdin --drop-in="$name" mach-clean-crypto-maintenance.service \
  mach-clean-crypto-maintenance-preview.service < "examples/systemd/$name"
systemd-analyze --user verify mach-clean-crypto-maintenance.service mach-clean-crypto-maintenance-preview.service
```

仅在下次启动生效，不为验证重启清理。隔离对照可用同版本 Python 在单核配额下重复生成、拆分 NUL 分隔路径，重建集合、引用字典并解析 JSON，比较各轮 `RssAnon`、峰值 RSS 和 CPU。观察缓存时在同样的缩比限额下反复读同一私有普通文件，分别记录 `/proc/self/io` 的 `read_bytes` 增量、cgroup `memory.stat` 的 `workingset_refault_file` 增量和 `memory.swap.current`；不要清空系统缓存。小工作集可能原本就不重读，超出余量的工作集仍会重读，不能据此推断整机收益。真实任务应等自然运行，按相近工作量比较；若耗时或内存变差，按 `63` 的撤销步骤把 `name` 换成 `64-machinepilot-maintenance-allocator.conf`，保留原线程配置。

### Git 定时扫描和审查的内存上限

`mach git init` 自动发现仓库时，用 [scandir](https://peps.python.org/pep-0471/) 逐项检查 `.git` 标记和子目录，不缓存或排序普通文件。按剩余目录预算用 [nsmallest](https://docs.python.org/3/library/heapq.html#heapq.nsmallest) 保留字典序在前的子目录，多取一项判断是否截断。仍按广度优先扫描，达到上限时不把部分结果当成完整清单。运行 `TMPDIR=/tmp python -I tests/smart_git/test_inventory.py` 可验证嵌套仓库、去重、排除、截断和状态计数。测试仓库请放到扫描根以外的私有临时目录；Git 忽略规则不等于自动发现的排除规则。

发现阶段按最多 64 KiB 的块读取 [Git porcelain v1 的 `-z` 输出](https://git-scm.com/docs/git-status#_porcelain_format_version_1)，不收集整份文件名列表。跨块只留当前字段的前四个字节及是否在等重命名/复制的原路径，文件名里的换行和非 UTF-8 字节不会改变计数。读取直到 EOF 和等待 Git 退出共用 10 秒；若超时、非零退出或记录截断，仍标记 `dirty=true` 并附 `error`，不要把此时的 `dirty_count=0` 解读为干净。此改动只限制扫描器处理状态输出的内存，不限制 Git 自身的索引或文件缓存。随下次发现自动生效，无需重启或手动触发审查；回退该改动即可恢复旧读取方式。

`mach git run` 的本地 `review` 路径会在读取跟踪文件的 `git diff --binary HEAD` 时执行原有的 8 MiB 上限，无需配置。超过上限会停止本次差异采集并报错，不修改原仓库，不用截断的补丁生成审查快照。可拆小跟踪文件改动后再审查。这个上限只针对补丁字节，不是 Git 子进程、模型或整台机器的内存上限。

[Python subprocess](https://docs.python.org/3/library/subprocess.html) 的整批捕获会把输出缓存在内存中，因此复用项目的管道读取器；不下调 [Git 大文件阈值](https://git-scm.com/docs/git-config.html)，避免改变文本差异的含义。用 Git 插件的 Python 3.15 运行 `python -I tests/smart_git/test_runtime.py RuntimeTests.test_patch_limit_preserves_exact_bytes_and_refuses_partial_input RuntimeTests.test_patch_reader_aborts_before_producer_finishes`，可在本地验证边界和提前停止行为，无需启动实际审查。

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

## 可选：让已有 USB swap 仅接收溢出页，或参与日常换页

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

开机时自动按保存的模式接入，未插盘则跳过。热插入后用 `sudo "$(command -v mach)" memory attach` 按相同模式接入。每次核对传输类型、分区、序列号、UUID、PARTUUID 和 swap 签名。没有已启用的内置交换区或其优先级仍为负时拒绝新接入。已在线但优先级不符时，`apply` 和 `attach` 只报错，不会擅自停用。

- `overflow`（默认）：USB 的 `PRIO` 严格低于所有内置交换区，例如 `-1` 对 `100`。优先使用内置盘。
- `shared`：用 [swapon --priority](https://github.com/util-linux/util-linux/blob/master/sys-utils/swapon.8.adoc) 匹配内置最高优先级，例如 `100` 对 `100`，让机械盘参与后续换页。不迁移已有内置页，不保证均分或提速。机械盘随机读写较慢，可能增加延迟；`USED` 是已分配的交换空间，zswap 可能缓存这些页，实际写盘看 `status` 的 USB 写入速率。

已登记的旧版先执行 `sudo "$(command -v mach)" memory upgrade`，无需重新登记。选择模式并核验：

```sh
sudo "$(command -v mach)" memory mode shared
swapon --show --bytes
mach memory status --seconds 10
```

回退到仅溢出：`sudo "$(command -v mach)" memory mode overflow`。只有显式切换且优先级不符时才会先检查回收余量，停用并重新接入登记的 USB 交换区，不停用内置 swap。读回优先级后才保存开机策略。若重新接入或保存失败，USB 可能已停用或在线模式与开机策略不同；检查 `swapon --show` 和 `mach memory status`，不要拔盘。

拔出前执行 `sudo "$(command -v mach)" memory detach`，检查 `swapon --show`，还须等待备份等写入结束并安全卸载同盒全部文件系统。停用失败时不要拔盘。`detach` 保留登记，下一次开机仍会尝试接入。

回滚：在已登记的交换盘仍连接时运行 `sudo "$(command -v mach)" memory uninstall`，恢复首次记录的值并移除托管文件。若升级后源码和原安装版本不一致，请使用原安装的 `sudo /usr/bin/python3 -I /usr/local/libexec/machinepilot-memory uninstall`。不删除分区或用户数据。`/etc/fstab` 不由本工具改写；如需恢复内置优先级，卸载后只还原对应选项，勿覆盖后续挂载变更，待正常重启生效。

依据：[内核 zswap 文档](https://docs.kernel.org/admin-guide/mm/zswap.html)、[swapon](https://man7.org/linux/man-pages/man8/swapon.8.html)、[GNU ddrescue](https://www.gnu.org/software/ddrescue/manual/ddrescue_manual.html)、[ntfsfix](https://manpages.ubuntu.com/manpages/noble/man8/ntfsfix.8.html)、[chkdsk](https://learn.microsoft.com/windows-server/administration/windows-commands/chkdsk)。这些系统工具以外部命令调用，不捆绑或复制其实现。