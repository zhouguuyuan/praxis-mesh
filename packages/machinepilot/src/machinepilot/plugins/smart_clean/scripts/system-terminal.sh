#!/usr/bin/env bash
# 密码只由真实终端的 sudo 提示读取；不重跑已完成的首次回收。
set -euo pipefail
umask 077
MODE="${1:-system-install}"
case "$MODE" in
  system-install) RESULT_BASE=system-terminal;;
  system-finish) RESULT_BASE=system-finish-terminal;;
  *) printf '只允许 system-install 或 system-finish。\n' >&2; exit 64;;
esac
STATE="${TC_STATE:-${XDG_STATE_HOME:-$HOME/.local/state}/machinepilot/clean}"
MACH="$HOME/.local/bin/mach"
[[ -x "$MACH" ]] || { printf '请先安装 mach 统一入口。\n' >&2; exit 1; }
mkdir -p "$STATE"
finish() {
  rc=$?
  trap - EXIT
  /usr/bin/python3 -I - "$STATE/$RESULT_BASE-result.json" "$rc" <<'PY'
import json,os,sys,tempfile,time
from pathlib import Path
path=Path(sys.argv[1]); fd,name=tempfile.mkstemp(dir=path.parent,prefix='.system-terminal-')
with os.fdopen(fd,'w') as stream:
    json.dump({'at':time.time(),'returncode':int(sys.argv[2]),'status':'success' if sys.argv[2]=='0' else 'failed'},stream)
    stream.flush();os.fsync(stream.fileno())
os.replace(name,path)
PY
  printf '\n本次退出码：%s，结果在 %s\n' "$rc" "$STATE/$RESULT_BASE-result.json"
  exit "$rc"
}
trap finish EXIT
printf 'MachinePilot 系统维护：仅在当前真实终端输入 sudo 密码。\n'
if [[ "$MODE" == system-finish ]]; then
  printf '仅修复状态读取权限并只读盘点，不重复首次回收。\n'
else
  printf '首次安装将配置原生日志限额并执行已登记的一次性回收；已有安装不得重复执行。\n'
fi
/usr/bin/sudo -v
ARGS=()
if [[ -n "${MACH_HOME:-}" ]]; then ARGS+=(--home "$MACH_HOME"); fi
"$MACH" "${ARGS[@]}" clean "$MODE" 2>&1 | /usr/bin/tee "$STATE/$RESULT_BASE.log"
