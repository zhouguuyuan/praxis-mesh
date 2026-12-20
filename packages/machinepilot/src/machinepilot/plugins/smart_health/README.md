# SmartHealth

宿主 psutil/nvidia-smi 只读采样，经受限协议送 worker，保存持续阈值、EWMA 和有界指标。无 GPU 工具或 SMART 权限显示 unavailable，不模拟数据，不将隔离 PID 视图冒称宿主进程。

最小策略 `{}`、权限 `{}`；`mach plugin enable smart-health` 后登记禁用资源，再启用、预览、执行。diagnose=true 且资源 ai/network 与 operate Runtime 已授权时才诊断持续异常；正常零调用，同一异常去重，模型不可用仍采集。不杀进程或恢复服务。`mach plugin schema smart-health` 查看阈值和过程预算。

内存抖动信号：由 `/proc/vmstat` pswpin/pswpout 两次采样差算出 `swap_io_mb_per_second`（阈值默认 20 MB/s），`/proc/pressure/memory` 的 some avg10 作 `memory_pressure_some_avg10`（默认 10%）；单独按 `zswpin/zswpout` 计算压缩池逻辑吞吐 `zswap_io_mb_per_second`，不算作磁盘流量。只有 PSI 持续超标、压缩池吞吐超过磁盘换页时才提示检查并发，压缩吞吐本身不触发异常。另采集 zswap 状态、`/proc/swaps` 设备（含 USB 判定）与按 VmSwap 排序的前 5 进程。文件缺失时值为 null 且不计异常。`memory_advice` 给出确定性中文建议（如启用 zswap、拔出 USB swap 前先 detach），不执行任何动作。
