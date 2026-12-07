# SmartHealth

宿主 psutil/nvidia-smi 只读采样，经受限协议送 worker，保存持续阈值、EWMA 和有界指标。无 GPU 工具或 SMART 权限显示 unavailable，不模拟数据，不将隔离 PID 视图冒称宿主进程。

最小策略 `{}`、权限 `{}`；`mach plugin enable smart-health` 后登记禁用资源，再启用、预览、执行。diagnose=true 且资源 ai/network 与 operate Runtime 已授权时才诊断持续异常；正常零调用，同一异常去重，模型不可用仍采集。不杀进程或恢复服务。`mach plugin schema smart-health` 查看阈值和过程预算。
