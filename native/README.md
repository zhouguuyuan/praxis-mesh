# 可选 Rust 内核

候选排名融合和 Embedding 数值校验。SQLite 仍负责归属和有效性检查，Core 只需 Python 与 SQLite。

在仓库根目录、已装本项目和测试依赖的 CPython >=3.11 虚拟环境运行。源码构建另需稳定版 Rust；已有匹配平台的 wheel 时只需安装 wheel。不要用原生 wheel 替换主程序。

```sh
python -m pip install 'maturin>=1.9,<2'
maturin build --release --locked --manifest-path native/Cargo.toml --out native/target/wheels
python -m pip install native/target/wheels/praxismesh_context_kernel-*.whl
python -c "from praxismesh.vectors import _vectors as active; assert active.__module__.startswith('praxismesh_context_kernel')"
python -m pytest -q tests/test_context_kernel.py
```

新进程自动加载。若扩展已安装但加载报错，检查平台与解释器 ABI；不会静默吞掉损坏的安装。要回退，在同一环境执行 `python -m pip uninstall praxismesh-context-kernel`，下次启动自动改用 Python。运行中的服务须按原发布流程安全重启。
