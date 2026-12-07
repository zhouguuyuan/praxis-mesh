# SmartDependency

只读盘点 apt/uv/pip/npm/已知 CLI；明确授权的 uv/pip/npm 项目更新在独立候选副本和环境中解析并运行登记验证。验证成功且源 HEAD/声明/lock 未变才写回，保留撤销记录，不替换生产 venv，不绕开锁文件。

需要 read_content+dependency_update，联网解析另需 network；撤销另需 restore。`mach plugin schema smart-dependency` 查看包版本目标、登记验证命令和预算。缺工具、离线、未知安装者均明确报告；apt 与全局 CLI 没有安装者契约时不自动更新，不把只读版本信息冒称升级完成。
