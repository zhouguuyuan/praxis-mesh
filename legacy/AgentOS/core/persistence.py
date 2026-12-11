"""持久化：存储根、原子写、Mission 记录读写。

⭐ 三类存储分开（`AgentOS/README.md::§6`）：

- **代码/规则/Schema** → Git（本仓）
- **活跃状态**（Mission、Task、Session）→ `.agentos/state/`（⛔ 不入 Git）
- **不可变证据/大件日志** → `.agentos/evidence/`、`.agentos/logs/`

存储根缺省 = 仓库根下 `.agentos/`，可用环境变量 `AGENTOS_ROOT` 覆盖（测试/多实例用）。
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from AgentOS.core.errors import AgentOSError
from AgentOS.core.identity import check_id

_AGENTOS_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def repo_root(explicit: str | os.PathLike[str] = "") -> Path:
    """复用宿主项目绑定，不能让通用 AgentOS 导入依赖 START 业务包。

    显式项目 > 宿主 AGENTOS_PROJECT_ROOT > 已知源码/安装布局。源码
    tools/agentos 保留仓根默认；普通安装只回包父目录，不冒充发现业务仓库。
    不根据 cwd 或无关祖先猜项目；状态根仍单独由 store_root 决定。
    """
    project = explicit or os.environ.get("AGENTOS_PROJECT_ROOT")
    if project:
        return Path(project).expanduser().resolve()
    package = Path(_AGENTOS_DIR).resolve()
    if package.name == "agentos" and package.parent.name == "tools":
        return package.parent.parent
    return package.parent


REPO_ROOT = str(repo_root())
DEFAULT_ROOT = os.path.join(REPO_ROOT, ".agentos")

SUB_DIRS = ("state", "missions", "events", "evidence", "workspaces", "logs", "cache")


def store_root(explicit: str = "") -> str:
    root = explicit or os.environ.get("AGENTOS_ROOT") or DEFAULT_ROOT
    return os.path.abspath(root)


def mission_path(root: str, mission_id: str) -> str:
    mission_id = check_id("MIS", mission_id)
    return os.path.join(root, "missions", f"{mission_id}.json")


def atomic_write_json(path: str, payload, *, exclusive: bool = False) -> None:
    """写临时文件 → fsync → 原子替换；`exclusive` 时目标已存在则拒绝覆盖。"""
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    handle = tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=directory,
                                         prefix=".agentos-", suffix=".json", delete=False)
    try:
        json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
        handle.close()
        if exclusive:
            os.link(handle.name, path)
            os.unlink(handle.name)
        else:
            os.replace(handle.name, path)
    except BaseException:
        try:
            os.unlink(handle.name)
        except OSError:
            pass
        raise


def read_json(path: str):
    if not os.path.isfile(path):
        raise AgentOSError(f"文件不存在：{path}")
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def read_jsonl(path) -> list[dict]:
    """读 JSONL 账本（每行一个对象）。缺件 / 坏行 / 非对象一律具名拒。

    ⚠️ **边界说明**：`scripts/cap.py::read_jsonl` 是同语义的另一份实现，**刻意不合并** ——
    `scripts/` 按本仓架构是**自包含进程根域**（`workflow/test_zero_consumer_items.py`
    把 `scripts` 登记为 A 类不可扩：脚本既不 import 仓内模块、也不被任何人 import）。
    业务侧（`AgentOS/knowledge/`）去 import 脚本会**把那个域翻成可扩**，方向也反了
    ⇒ 本函数是**本层自用**的 IO 原语，⛔ 不是「同一个量的第二个定义」（两者的判据不同源、也不同消费者）。
    """
    path = Path(path) if not isinstance(path, Path) else path
    if not path.is_file():
        raise ValueError(f"missing required ledger: {path}")
    result: list[dict] = []
    for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path}:{line_no}: invalid JSON: {exc}") from exc
        if not isinstance(value, dict):
            raise ValueError(f"{path}:{line_no}: record must be an object")
        result.append(value)
    return result


def id_highwater(directory: str) -> int:
    """已分配的最大流水号；ID 永不复用，删除记录不得让编号回退。"""
    path = os.path.join(directory, ".ids.highwater")
    if not os.path.isfile(path):
        return 0
    try:
        with open(path, encoding="utf-8") as handle:
            value = int(handle.read().strip() or 0)
    except (OSError, ValueError) as exc:
        raise AgentOSError(f"ID 高水位文件不可读：{path}") from exc
    if value < 0:
        raise AgentOSError(f"ID 高水位文件非法：{path}")
    return value


def set_id_highwater(directory: str, value: int) -> None:
    """只增不减：写入前复核现有值，防止并发/回滚把水位调低。"""
    path = os.path.join(directory, ".ids.highwater")
    current = id_highwater(directory)
    if not isinstance(value, int) or isinstance(value, bool) or value < current:
        raise AgentOSError(f"ID 高水位不得回退：{current} -> {value!r}")
    atomic_write_json(path, value)


def list_missions(root: str) -> list[str]:
    directory = os.path.join(root, "missions")
    if not os.path.isdir(directory):
        return []
    return sorted(name[:-5] for name in os.listdir(directory)
                  if name.endswith(".json") and not name.startswith("."))
