# 本机计算：先测量，再分配线程

`mach compute` 是本地前台 CLI，不开服务，不会接管其它进程。只运行你信任的命令和解释器；它不是沙箱、队列、提权入口或资源授权。已有作业池先做准入，再在作业内调用本命令。没有更改机器级配置，撤销时直接使用原命令即可。

## 由 PraxisMesh 统一准入

在包含计算入口的 PraxisMesh 版本中，使用 `praxismesh compute status` 查看共享池，用 `praxismesh compute bench --threads 2 --memory-mb 1024` 或 `praxismesh compute run --threads 2 --apply -- python3 script.py` 实际申请资源。平台在调用 PATH 上的 `mach` 前持有租约，传递线程环境、CPU 亲和性和租约 FD，前台退出后释放。`mach compute status` 仍表示本机上限，不是池内余额；单独运行 `mach` 不会隐式启动平台或另建租约。

## 使用

```sh
mach compute status
mach compute bench --threads 2
mach compute run --threads 2 --workers 2 -- python3 -c 'import os; print(os.environ["OMP_NUM_THREADS"])'
# 预览确认后加 --apply，输出 1
mach compute run --apply --threads 2 --workers 2 -- python3 -c 'import os; print(os.environ["OMP_NUM_THREADS"])'
```

- `status` 和 `run` 只用标准库。`status` 报的是亲和性、可见物理核、cgroup v2 祖先配额、内存和主机 PSI（CPU some、memory/io full，10 秒平均百分比）。`null` 表示没有可见的有限值或未测得，不表示资源独占；`cpu_budget` 是上限，不是空闲数或租约。内存余量未扣可回收缓存。
- `run`、`profile` 默认预览，不打印命令参数。`--apply` 直接 exec，不经 shell，保留退出码。`--workers` 指目标程序已有的并发数，不会替你启动多个副本。按总预算整除并发数，限制 OpenMP、BLAS、NumExpr、Numba、Polars、Rayon 等环境变量，不抬升已有较小上限。默认最多 2 个物理核份额；显式值不能超过亲和性、可见 CPU 配额和父级 `CQ_INNER_THREADS` / `MACH_COMPUTE_THREADS`。应用显式重设线程、独立线程池及子进程总数不受硬限制。业务内的 DuckDB 连接需显式配置 `threads`，不要假定它服从 BLAS 变量。
- 启动前可用内存不足 2 GiB、交换区占用超过 90% 或内存 full PSI ≥10% 拒绝执行。基准另检查可见 cgroup 内存余量。并非持续监控；长任务仍由原作业管理器管理。
- `bench` 使用 1048576 个 int64 做相同的筛选、平方、求和。共享只读 NumPy 映射、核验 Arrow 缓冲区地址；输出首次调用、后五次中位数、CPU 秒、吞吐量、当前 PSS 和进程峰值 RSS。任何一次答案不等都失败。计时不含环境启动和输入构造；不要把算子速度外推为应用加速。Numba 首次包含编译，Joblib 切片只适合足够大的工作量。

## 可选环境与剖析

源码树本机优先使用 `.work/hpc/venv/bin/python`（非 root），也可用 `--python` 指定安装了依赖的可信解释器。新机器可在源仓根目录创建独立环境：

```sh
python3 -m venv .work/hpc/venv
.work/hpc/venv/bin/python -m pip install '.[compute]'
mach compute bench --python .work/hpc/venv/bin/python
# 只接受新目录。下面以自带基准为例；替换为业务脚本时，解释器也要有业务依赖。
mach compute profile --tool memray --output-dir .work/alloc-example --apply -- src/machinepilot/compute_bench.py
.work/hpc/venv/bin/python -I -m memray stats .work/alloc-example/memray.bin
mach compute profile --tool scalene --output-dir .work/cpu-example --apply -- src/machinepilot/compute_bench.py
```

剖析会真实执行脚本，记录可能含路径、参数和代码，保留在本地。目标脚本按 `-I` 隔离运行，不能依赖当前目录或 `PYTHONPATH` 注入包。未启用在线建议。总分配字节、分配器峰值、PSS 与 RSS 不同，不能相加。缺包用 `--python` 选择正确环境，不要安装到系统 Python。

有现成的本地 [HyperQueue](https://github.com/It4innovations/hyperqueue)（MIT）调用方可用 `machinepilot.compute.hq_task(job, argv, cpus=2)` 创建 `ResourceRequest` 并同步线程环境。它不提交任务，也不启动集群；只在已有预算内使用，不与现有作业池重复分配。

## 来源和取舍

第三方包通过独立环境使用，按各上游协议分发，未嵌入 MachinePilot。源码快照可离线查阅，不参与加载。版本以 `pyproject.toml` 的 `compute` extra 为准。

- [NumPy](https://github.com/numpy/numpy)、[Numba](https://github.com/numba/numba)、[Joblib](https://github.com/joblib/joblib)、[threadpoolctl](https://github.com/joblib/threadpoolctl)、[psutil](https://github.com/giampaolo/psutil)（BSD 系列）：映射、编译、线程对照、原生线程限制和内存读数。BLAS 采用 NumPy 实际加载的实现，不替换系统库。
- [DuckDB](https://github.com/duckdb/duckdb)、[Polars](https://github.com/pola-rs/polars)（MIT）、[Arrow](https://github.com/apache/arrow)（Apache-2.0）：复用相同列式输入，不另建存储服务。
- [Scalene](https://github.com/plasma-umass/scalene)、[Memray](https://github.com/bloomberg/memray)（Apache-2.0）：按需剖析；使用 [PSI](https://docs.kernel.org/accounting/psi.html)、[cgroup v2](https://docs.kernel.org/admin-guide/cgroup-v2.html) 和 sysfs 只读接口，不嵌入内核代码，不需要放宽 perf 权限。单机已有调度器时，不再叠加 Ray、Dask 或 Slurm。

基础回归：`.venv/bin/python -I -m pytest tests/test_compute.py tests/test_memory.py tests/test_platform_optional_dependencies.py`。另实跑 `bench` 和上述两类剖析，基础测试通过不证明可选发行包可运行。
