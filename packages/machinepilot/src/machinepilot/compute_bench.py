"""固定内存上界的本地计算对照；独立解释器运行，不向基础 CLI 引入数值库。"""
import json
import os
import resource
import statistics
import tempfile
import time
from pathlib import Path


def measure(fn, expected, rows):
    wall, cpu = [], []
    for _ in range(6):
        start, used = time.perf_counter(), time.process_time()
        result = fn()
        wall.append(time.perf_counter() - start)
        cpu.append(time.process_time() - used)
        if result != expected:
            raise ValueError(f'不同后端的结果不等：{result} != {expected}')
    median = statistics.median(wall[1:])
    return {'first_s': wall[0], 'median_s': median, 'cpu_median_s': statistics.median(cpu[1:]),
                'rows_per_s': rows / median}


def sum_squares(values):
    total = 0
    for x in values:
        if x >= 512:
            total += x * x
    return total


def main():
    import duckdb
    import numba
    import numpy as np
    import polars as pl
    import psutil
    import pyarrow as pa
    from joblib import Parallel, delayed
    from threadpoolctl import threadpool_info, threadpool_limits

    threads = int(os.environ.get('MACH_COMPUTE_THREADS', '1'))
    pa.set_cpu_count(threads)
    pa.set_io_thread_count(threads)
    rows = 1 << 20
    expected = sum_squares(range(1024)) * (rows // 1024)
    kernel = numba.njit(sum_squares, nogil=True)
    results = {}
    with tempfile.TemporaryDirectory(prefix='mach-bench-') as tmp, threadpool_limits(limits=1):
        # 只读映射由所有后端共享，数据生成和工作区清理不计入算子耗时。
        path = Path(tmp) / 'values.npy'
        np.save(path, np.arange(rows, dtype=np.int64) % 1024, allow_pickle=False)
        values = np.load(path, mmap_mode='r', allow_pickle=False)
        table = pa.table({'v': values})
        if table['v'].chunk(0).buffers()[1].address != values.ctypes.data:
            raise RuntimeError('Arrow 未复用只读输入缓冲区')
        results['numpy'] = measure(lambda: np.sum(values * values, where=values >= 512), expected, rows)
        results['numba'] = measure(lambda: kernel(values), expected, rows)
        with Parallel(n_jobs=threads, backend='threading') as parallel:
            chunks = np.array_split(values, threads)
            results['joblib_numba'] = measure(
                lambda: sum(parallel(delayed(kernel)(chunk) for chunk in chunks)), expected, rows)
        with duckdb.connect(':memory:', config={'threads': threads, 'memory_limit': '128MB'}) as con:
            con.register('shared_input', table)
            query = 'SELECT sum(v*v) FROM shared_input WHERE v >= 512'
            def query_sum():
                row = con.execute(query).fetchone()
                if row is None:
                    raise ValueError('DuckDB 未返回聚合结果')
                return row[0]

            results['duckdb_arrow'] = measure(query_sum, expected, rows)
        v = pl.col('v')
        plan = pl.from_arrow(table).lazy().filter(v >= 512).select((v * v).sum())
        results['polars_arrow'] = measure(lambda: plan.collect().item(), expected, rows)
        pools = [(p['internal_api'], p['num_threads']) for p in threadpool_info()]
        memory = psutil.Process().memory_full_info()
        print(json.dumps({'rows': rows, 'expected': expected, 'threads': threads, 'pools': pools,
                              'polars_threads': pl.thread_pool_size(), 'arrow_threads': pa.cpu_count(),
                              'results': results, 'pss_bytes': getattr(memory, 'pss', None),
                              'peak_rss_kib': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}))


if __name__ == '__main__':
    try:
        main()
    except ImportError as exc:
        raise SystemExit(f'{exc}；请安装 machinepilot[compute] 或用 --python 指定计算环境') from exc
