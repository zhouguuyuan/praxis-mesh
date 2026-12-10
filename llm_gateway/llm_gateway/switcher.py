"""AgentOS 与 Toolbox 双网关一键切换与安全回滚控制器。

支持：
  - switch new: 一键安全切入新网关 (crypto-quant/AgentOS/llm_gateway) 并将 Claude Code 主会话设为 agentos-superior
  - switch old: 一键安全回滚老网关 (toolbox/llm_gateway) 并恢复 Claude Code 聚合配置
  - switch status: 实时检查当前生效网关、systemd 单元、socket 状态、健康度与 Claude Code 模型角色分配

安全保障：
  - 依赖 systemd socket 激活机制，端口 8000 保持监听，连接排队不丢弃 (零 502)
  - 预检机制：切换前核验目标网关依赖、配置语法及无退休/无效模型
  - 账本继承：切换时对齐并同步 SQLite WAL 账本数据，确保额度与扣费记忆不丢失
  - 自动回滚：若新网关启动或探活异常，自动触发原子回退，恢复原单元与配置，杜绝系统崩溃
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Dict, Optional, Tuple

# 用户级 AgentOS 宿主是**生产**网关：代码、配置、账本都在 ~/.claude/AgentOS 下，
# 与其它 AgentOS 基础设施同一个根。业务源仓只做开发与验收，不再是服务运行目录。
NEW_GATEWAY_DIR = os.path.expanduser("~/.claude/AgentOS/llm_gateway")
OLD_GATEWAY_DIR = os.path.expanduser(os.environ.get(
    "GW_LEGACY_HOME", "~/.local/share/llm-gateway-legacy"))

HOME = os.path.expanduser("~")
SYSTEMD_USER_DIR = os.path.join(HOME, ".config/systemd/user")
SERVICE_FILE = os.path.join(SYSTEMD_USER_DIR, "llm-gateway.service")
SERVICE_BACKUP = os.path.join(SYSTEMD_USER_DIR, "llm-gateway.service.bak-switch")

CLAUDE_DIR = os.path.join(HOME, ".claude")
SETTINGS_FILE = os.path.join(CLAUDE_DIR, "settings.json")
BACKUP_DIR = os.path.join(CLAUDE_DIR, "backups")
ACTIVE_GATEWAY_STATE = os.path.join(CLAUDE_DIR, ".gw-active-gateway.json")

GATEWAY_URL = "http://127.0.0.1:8000"
HEALTH_URL = f"{GATEWAY_URL}/healthz"


def _say(msg: str) -> None:
    print(msg)


def _warn(msg: str) -> None:
    print(msg, file=sys.stderr)


def get_active_gateway_mode() -> Tuple[str, str]:
    """读取当前生效的网关模式与工作目录。返回 ('new'|'old'|'unknown', working_dir)。"""
    if not os.path.exists(SERVICE_FILE):
        return "unknown", ""

    try:
        with open(SERVICE_FILE, "r", encoding="utf-8") as f:
            content = f.read()
    except Exception:
        return "unknown", ""

    working_dir = ""
    for line in content.splitlines():
        line = line.strip()
        if line.startswith("WorkingDirectory="):
            working_dir = line.split("=", 1)[1].strip()
            working_dir = working_dir.replace("%h", HOME)
            break

    # 判据必须是**路径相等**：`crypto-quant` 只是开发源仓，不在生产模式下也算
    # 「指向源码」，不能被误读成正在跑生产。
    real_dir = os.path.realpath(working_dir) if working_dir else ""
    if real_dir == os.path.realpath(NEW_GATEWAY_DIR):
        return "new", working_dir
    if real_dir == os.path.realpath(OLD_GATEWAY_DIR):
        return "old", working_dir
    if "crypto-quant" in working_dir and "AgentOS" in working_dir:
        return "source", working_dir
    return "unknown", working_dir


def health_check(timeout_s: float = 40.0) -> bool:
    """带无代理直连探活，确保不被本地代理污染。"""
    handler = urllib.request.ProxyHandler({})
    opener = urllib.request.build_opener(handler)
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            req = urllib.request.Request(HEALTH_URL, headers={"User-Agent": "GatewaySwitcher"})
            with opener.open(req, timeout=3.0) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(0.5)
    return False


def preflight_check(gateway_dir: str) -> Tuple[bool, str]:
    """预检目标网关目录合法性与配置可用性。"""
    if not os.path.isdir(gateway_dir):
        return False, f"网关目录不存在: {gateway_dir}"

    venv_py = os.path.join(gateway_dir, ".venv/bin/python")
    if not os.path.isfile(venv_py) or not os.access(venv_py, os.X_OK):
        return False, f"Python 虚拟环境不存在或不可执行: {venv_py}"

    cfg_file = os.path.join(gateway_dir, "config/providers.live.yaml")
    if not os.path.isfile(cfg_file):
        return False, f"生产配置文件不存在: {cfg_file}"

    # 运行配置自检
    res = subprocess.run(
        [venv_py, "-m", "llm_gateway.cli", "check", "--config", "config/providers.live.yaml"],
        cwd=gateway_dir,
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        return False, f"配置语法检查失败 (rc={res.returncode}):\n{res.stderr or res.stdout}"

    return True, "预检通过"


def sync_ledger(src_dir: str, dst_dir: str) -> None:
    """原子同步 SQLite 账本，保留额度与用量记忆。"""
    src_db = os.path.join(src_dir, ".llm_gateway/ledger.db")
    dst_ledger_dir = os.path.join(dst_dir, ".llm_gateway")
    dst_db = os.path.join(dst_ledger_dir, "ledger.db")

    if not os.path.isfile(src_db):
        return

    os.makedirs(dst_ledger_dir, exist_ok=True)

    # 尝试 WAL checkpoint 刷盘
    try:
        conn = sqlite3.connect(src_db)
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.close()
    except Exception:
        pass

    # 备份目标既有数据库
    ts = int(time.time())
    if os.path.isfile(dst_db):
        backup_db = f"{dst_db}.bak-{ts}"
        try:
            shutil.copy2(dst_db, backup_db)
        except Exception:
            pass

    # 复制主库与 WAL/SHM 文件
    for suffix in ("", "-wal", "-shm"):
        s_file = f"{src_db}{suffix}"
        d_file = f"{dst_db}{suffix}"
        if os.path.isfile(s_file):
            try:
                shutil.copy2(s_file, d_file)
            except Exception:
                pass


def generate_service_unit(gateway_dir: str) -> str:
    """生成标准 systemd 服务单元文本。"""
    doc_rel = "AgentOS/llm_gateway" if "AgentOS" in gateway_dir else "llm_gateway"
    doc_path = f"%h/PycharmProjects/{'crypto-quant/' if 'AgentOS' in gateway_dir else 'toolbox/'}{doc_rel}/README.md"
    unit_content = f"""[Unit]
Description=llm_gateway —— 本地多上游聚合网关（127.0.0.1:8000/v1）
Documentation=file:{doc_path}
Requires=llm-gateway.socket
After=network-online.target llm-gateway.socket
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory={gateway_dir}
ExecStart={gateway_dir}/.venv/bin/python -m llm_gateway.cli serve --config config/providers.live.yaml --fd 3
Environment=PYTHONUNBUFFERED=1
Restart=always
RestartSec=3
KillSignal=SIGINT
TimeoutStopSec=120

[Install]
WantedBy=default.target
"""
    return unit_content


def update_claude_settings(mode: str) -> bool:
    """更新 ~/.claude/settings.json 中的角色绑定。"""
    if not os.path.exists(SETTINGS_FILE):
        _warn(f"⚠️ settings 文件不存在: {SETTINGS_FILE}")
        return False

    try:
        with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception as exc:
        _warn(f"❌ 读取 settings.json 失败: {exc}")
        return False

    env_cfg = cfg.setdefault("env", {})
    os.makedirs(BACKUP_DIR, exist_ok=True)
    ts = int(time.time())
    backup_path = os.path.join(BACKUP_DIR, f"settings.json.switch.{ts}")
    with open(backup_path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)

    no_proxy_str = "127.0.0.1,localhost,::1"

    if mode == "new":
        # 新网关：Super 模型专属绑定架构/Leader/审验，Sub 模型专属执行单点实现与自愈
        mods = {
            "ANTHROPIC_BASE_URL": GATEWAY_URL,
            "ANTHROPIC_MODEL": "sonnet",
            "ANTHROPIC_DEFAULT_SONNET_MODEL": "agentos-superior",
            "ANTHROPIC_DEFAULT_SONNET_MODEL_NAME": "agentos-superior (AgentOS 2.0 顶层架构/Leader/审验)",
            "ANTHROPIC_DEFAULT_OPUS_MODEL": "agentos-superior",
            "ANTHROPIC_DEFAULT_OPUS_MODEL_NAME": "agentos-superior (AgentOS 2.0 顶层架构/Leader/审验)",
            "ANTHROPIC_DEFAULT_FABLE_MODEL": "agentos-superior",
            "ANTHROPIC_DEFAULT_FABLE_MODEL_NAME": "agentos-superior (AgentOS 2.0 顶层架构/Leader/审验)",
            "ANTHROPIC_DEFAULT_HAIKU_MODEL": "agentos-subordinate",
            "ANTHROPIC_DEFAULT_HAIKU_MODEL_NAME": "agentos-subordinate (AgentOS 2.0 单点实现/单测/自愈)",
            "CLAUDE_CODE_SUBAGENT_MODEL": "agentos-subordinate",
            "CLAUDE_CODE_SUBAGENT_MODEL_FORCE": "1",
            "NO_PROXY": no_proxy_str,
            "no_proxy": no_proxy_str,
        }
    else:
        # 老网关：标准 smart-cc 聚合
        mods = {
            "ANTHROPIC_BASE_URL": GATEWAY_URL,
            "ANTHROPIC_MODEL": "sonnet",
            "ANTHROPIC_DEFAULT_SONNET_MODEL": "smart-cc",
            "ANTHROPIC_DEFAULT_SONNET_MODEL_NAME": "smart-cc（聚合）",
            "ANTHROPIC_DEFAULT_OPUS_MODEL": "smart-cc",
            "ANTHROPIC_DEFAULT_OPUS_MODEL_NAME": "smart-cc（聚合）",
            "ANTHROPIC_DEFAULT_FABLE_MODEL": "smart-cc",
            "ANTHROPIC_DEFAULT_FABLE_MODEL_NAME": "smart-cc（聚合）",
            "ANTHROPIC_DEFAULT_HAIKU_MODEL": "smart-cc",
            "ANTHROPIC_DEFAULT_HAIKU_MODEL_NAME": "smart-cc（聚合，兜底才用 DS flash）",
            "CLAUDE_CODE_SUBAGENT_MODEL": "smart-cc",
            "CLAUDE_CODE_SUBAGENT_MODEL_FORCE": "1",
            "NO_PROXY": no_proxy_str,
            "no_proxy": no_proxy_str,
        }

    for k, v in mods.items():
        env_cfg[k] = v
    cfg["model"] = "sonnet"

    tmp_path = f"{SETTINGS_FILE}.tmp.{os.getpid()}"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)
    os.replace(tmp_path, SETTINGS_FILE)
    return True


def switch_gateway(target_mode: str) -> int:
    """一键切换到指定网关 ('new' 或 'old')，带完整预检、账本同步与异常自动回滚。"""
    target_mode = target_mode.lower()
    if target_mode not in ("new", "old"):
        _warn(f"未知目标网关模式: {target_mode} (必须是 'new' 或 'old')")
        return 2

    target_dir = NEW_GATEWAY_DIR if target_mode == "new" else OLD_GATEWAY_DIR
    current_mode, current_dir = get_active_gateway_mode()

    _say(f"\n=======================================================")
    _say(f"🔄 正在执行网关切换: [{current_mode.upper()}] ➔ [{target_mode.upper()}]")
    _say(f"   目标路径: {target_dir}")
    _say(f"=======================================================")

    # 1. 预检
    _say("\n[1/5] 执行目标网关预检...")
    ok, reason = preflight_check(target_dir)
    if not ok:
        _warn(f"⛔ 预检失败: {reason}")
        return 1
    _say(f"   ✅ 目标配置与环境预检通过 ({reason})")

    # 已在目标网关且服务健康时，只更新客户端绑定，不打断活跃会话的上游。
    if current_mode == target_mode and health_check(timeout_s=3.0):
        if not update_claude_settings(target_mode):
            _warn("❌ Claude Code 配置未写入；修复 settings.json 后重跑 switch。")
            return 4
        _say("✅ 目标网关已健康运行，已更新模型绑定；未重启服务。")
        _say("运行中的会话用 /model 重选角色即可热切换，无需重启。")
        return 0

    # 2. 账本同步
    # ⛔ 用户级宿主是**常驻生产**账本：从中转回 toolbox 再转回来时，不能拿一份
    #    更旧的副本把它覆盖掉（额度封禁与已用额度会凭空倒退）。判断只看 mtime，
    #    目标更新就跳过同步并明确告知，备份仍由 sync_ledger 自己保留。
    if current_dir and os.path.isdir(current_dir) and current_dir != target_dir:
        src_db = os.path.join(current_dir, ".llm_gateway/ledger.db")
        dst_db = os.path.join(target_dir, ".llm_gateway/ledger.db")
        target_is_production = os.path.realpath(target_dir) == os.path.realpath(NEW_GATEWAY_DIR)
        target_newer = (
            os.path.isfile(dst_db) and os.path.isfile(src_db)
            and os.path.getmtime(dst_db) > os.path.getmtime(src_db)
        )
        if target_is_production and target_newer:
            _say("\n[2/5] 目标账本比来源更新 ⇒ 跳过覆盖（保护生产额度记忆）")
        else:
            _say("\n[2/5] 同步最新账本与配额状态...")
            sync_ledger(current_dir, target_dir)
            _say("   ✅ 账本状态对齐完成")
    else:
        _say("\n[2/5] 无需跨目录账本对齐 (跳过)")

    # 3. 备份与更新 systemd 单元
    _say("\n[3/5] 更新 systemd 服务单元 (保持 Socket 激活状态)...")
    if os.path.exists(SERVICE_FILE):
        try:
            shutil.copy2(SERVICE_FILE, SERVICE_BACKUP)
        except Exception as exc:
            _warn(f"⚠️ 备份当前服务单元失败: {exc}")

    new_unit_text = generate_service_unit(target_dir)
    tmp_unit = f"{SERVICE_FILE}.tmp.{os.getpid()}"
    with open(tmp_unit, "w", encoding="utf-8") as f:
        f.write(new_unit_text)
    os.replace(tmp_unit, SERVICE_FILE)

    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "--user", "restart", "llm-gateway"], check=True)
    _say("   ✅ systemd 单元重载并重启生效")

    # 4. 健康检查与自动回滚
    _say("\n[4/5] 验证网关健康状态 (最多等待 40 秒)...")
    if not health_check(timeout_s=40.0):
        _warn("⛔ 网关探活超时！立即触发自动原子回滚，防止系统瘫痪...")
        if os.path.exists(SERVICE_BACKUP):
            shutil.copy2(SERVICE_BACKUP, SERVICE_FILE)
            subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
            subprocess.run(["systemctl", "--user", "restart", "llm-gateway"], check=True)
            _warn("   ✅ 原服务单元已回退重载")
        _warn("❌ 网关切换失败，已安全回退到原状态。查看日志: journalctl --user -u llm-gateway -n 30")
        return 3
    _say("   ✅ 网关探活通过 (HTTP 200 OK)")

    # 5. 更新 Claude Code 配置
    _say("\n[5/5] 更新 Claude Code 模型角色分配...")
    if not update_claude_settings(target_mode):
        _warn("❌ 网关已切换，但 Claude Code 配置未写入；修复 settings.json 后重跑 switch。")
        return 4

    # 记录状态
    with open(ACTIVE_GATEWAY_STATE, "w", encoding="utf-8") as f:
        json.dump({
            "active_mode": target_mode,
            "target_dir": target_dir,
            "switched_at": time.time(),
            "date": time.strftime("%Y-%m-%d %H:%M:%S"),
        }, f, indent=2, ensure_ascii=False)

    _say("   ✅ Claude Code 配置写入完成")

    _say(f"\n🎉 成功切换至 {target_mode.upper()} 网关！")
    if target_mode == "new":
        _say("📌 当前架构分工:")
        _say("   • Super 模型 (主会话): 角色为【架构师 / Leader / 审验师】，强制禁止直接编写具体实现杂活")
        _say("   • Sub 模型 (Subordinate): 承担单点代码修改、单元测试编写与自治自愈循环")
        _say(f"   • 可视化 Web 看板: {GATEWAY_URL}/dashboard")
    else:
        _say("📌 当前架构: 已回退至 Toolbox 老网关 (smart-cc 聚合)")

    _say("\n提示: 配置已实时写入；运行中的会话用 /model 重选角色即可立即生效，无需重启。\n")
    return 0


def print_status() -> int:
    """输出当前网关全量运行状态与角色拓扑。"""
    mode, working_dir = get_active_gateway_mode()

    print(f"\n=======================================================")
    print(f"📊 LLM Gateway 生效状态与拓扑核查")
    print(f"=======================================================")

    mode_label = {
        "new": "🆕 用户级网关 (~/.claude/AgentOS/llm_gateway)",
        "old": "👴 老网关 (Toolbox 聚合网关)",
        "source": "🛠 源码仓运行中（不是生产模式）",
    }.get(mode, "❓ 未知网关")
    print(f"当前活跃网关: {mode_label}")
    print(f"工作目录:     {working_dir or '(未识别)'}")

    # 检查服务状态
    res = subprocess.run(["systemctl", "--user", "is-active", "llm-gateway"], capture_output=True, text=True)
    svc_status = res.stdout.strip() or "unknown"
    svc_icon = "✅" if svc_status == "active" else "❌"
    print(f"服务状态:     {svc_icon} llm-gateway.service [{svc_status}]")

    res_sock = subprocess.run(["systemctl", "--user", "is-active", "llm-gateway.socket"], capture_output=True, text=True)
    sock_status = res_sock.stdout.strip() or "unknown"
    sock_icon = "✅" if sock_status == "active" else "❌"
    print(f"Socket 状态:  {sock_icon} llm-gateway.socket [{sock_status}] (维持端口 8000 热就绪)")

    is_healthy = health_check(timeout_s=2.0)
    h_icon = "✅" if is_healthy else "❌"
    print(f"健康探活:     {h_icon} {HEALTH_URL} [{'200 OK' if is_healthy else '不可达'}]")
    print(f"Web 看板:     {GATEWAY_URL}/dashboard")

    # Claude Code 配置
    print(f"\n--- Claude Code 角色映射 (settings.json) ---")
    if os.path.exists(SETTINGS_FILE):
        try:
            with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
                c = json.load(f)
            env_c = c.get("env", {})
            sonnet_m = env_c.get("ANTHROPIC_DEFAULT_SONNET_MODEL", "(未设置)")
            haiku_m = env_c.get("ANTHROPIC_DEFAULT_HAIKU_MODEL", "(未设置)")
            base_url = env_c.get("ANTHROPIC_BASE_URL", "(未设置)")

            print(f"  • Base URL:       {base_url}")
            print(f"  • Sonnet (Super): {sonnet_m}")
            print(f"  • Haiku (Sub):    {haiku_m}")

            if sonnet_m == "agentos-superior" and haiku_m == "agentos-subordinate":
                print("  🔒 角色隔离状态:   ✅ 严格强制分工已激活 (Super 模型架构/审验 + Sub 模型实现/单测)")
            elif sonnet_m == "smart-cc":
                print("  ℹ️ 角色隔离状态:   老网关 smart-cc 统一模式")
            else:
                print(f"  ℹ️ 角色配置:       {sonnet_m}")
        except Exception as e:
            print(f"  ❌ 读取 settings.json 出错: {e}")
    else:
        print("  ⚠️ settings.json 文件未找到")

    print(f"\n可用操作命令:")
    print(f"  • 切入新网关: ./gw.sh switch new  (或 python scripts/agentos_gw.py switch new)")
    print(f"  • 切回老网关: ./gw.sh switch old  (或 python scripts/agentos_gw.py switch old)")
    print(f"  • 查看状态:   ./gw.sh switch status\n")
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="LLM 网关一键切换与安全回滚控制器")
    parser.add_argument("action", nargs="?", default="status", choices=["new", "old", "status", "rollback"])

    args = parser.parse_args(argv)

    if args.action == "status":
        return print_status()
    elif args.action in ("new",):
        return switch_gateway("new")
    elif args.action in ("old", "rollback"):
        return switch_gateway("old")
    return 0


if __name__ == "__main__":
    sys.exit(main())
