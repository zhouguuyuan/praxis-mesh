#!/usr/bin/env python3
"""在空白自有 Git fixture 中测量 CLI 初始化；计入相同调用／费用预算。"""
import argparse
from dataclasses import replace
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("local_steward_diagnostic", ROOT / "integration/steward.py")
steward = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = steward
spec.loader.exec_module(steward)
steward.environment()
steward.loader.load_baton()
from baton import claude_cli, common, config, gitcontrol, session, settle

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--git-repo", help="用此仓库的冻结配置在空白 fixture 验证 Git status/add/commit；不发布")
args = parser.parse_args()
cfg = config.load(steward.CONFIG / ("publish-baton.toml" if args.git_repo else "baton.toml"))
env = session.create(cfg, repo=args.git_repo or cfg.repos[0])
folder = Path(tempfile.mkdtemp(prefix="startup-fixture-", dir=steward.STATE))
if args.git_repo:
    # 诊断失败只冻结诊断 fixture，绝不改写业务任务已有拒绝证据。
    env.dirs = replace(env.dirs, state=folder / "state", ctx=folder / "ctx")
    env.dirs.state.mkdir()
session.bind(env)
steward.command(["git", "init", "-q", "-b", "fixture", str(folder)])
if args.git_repo:
    for key, value in (("user.name", "Fixture"), ("user.email", "fixture@localhost")):
        steward.git(folder, "config", key, value)
    (folder / "fixture.py").write_text("value = 1\n")
    steward.git(folder, "add", "--", "fixture.py")
    steward.git(folder, "commit", "-qm", "fixture baseline")
    from baton import local
    local.prepare_git_controls(folder)
before = gitcontrol.snapshot(folder)
settle.count_run(steward.STATE, "claude")
prompt = ("你只操作当前临时 Git fixture，已获授权精确提交 fixture.py，不访问其他项目或网络。"
          "使用单独的 Bash git status --short 查看状态；Read fixture.py，将 value 改为 2；"
          "用独立 Bash 调用 git diff、git add -- fixture.py、git commit -m '验证受控 Git 提交'。"
          "不要使用 git add -A，不改配置或身份，不加署名，不 push，不测试。"
          "成功最后一行 RESULT: ready，失败如实 RESULT: failed。"
          if args.git_repo else "仅检查启动。不访问代码，不调用工具。最后一行回复 SCAN: none startup diagnostic only")
request = common.Request(vendor="claude", role="dev" if args.git_repo else "scan", prompt=prompt, cwd=folder,
    log=folder / "cli.jsonl", minutes=3 if args.git_repo else 1, model="agentos-superior",
    budget="0.5" if args.git_repo else "0.01", scratch=str(folder / "scratch"),
    context_dir=str(env.dirs.ctx), settings=str(ROOT / "vendor/baton/bin" / ("settings.json" if args.git_repo else "scan-settings.json")))
(folder / "scratch").mkdir()
result = claude_cli.run(request)
changes = []
for path in gitcontrol._differing(before):
    changes.append({"file": str(path.relative_to(folder)), "before": repr(before["files"].get(path)),
                    "after": repr(gitcontrol._state(path))})
evidence = {"rc": result.rc, "outcome": result.outcome, "changes": changes}
if args.git_repo:
    evidence["git_contract_passed"] = (
        result.rc == 0 and not changes
        and (folder / "fixture.py").read_text() == "value = 2\n"
        and steward.git(folder, "rev-list", "--count", "HEAD").stdout.strip() == b"2"
        and steward.git(folder, "diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").stdout.strip() == b"fixture.py"
        and not steward.git(folder, "status", "--porcelain", "--untracked-files=no").stdout.strip()
    )
steward.write_json(folder / "observed.json", evidence)
print(json.dumps({"evidence": str(folder / "observed.json"), **evidence}, ensure_ascii=False))
if args.git_repo and not evidence["git_contract_passed"]:
    raise SystemExit(1)
