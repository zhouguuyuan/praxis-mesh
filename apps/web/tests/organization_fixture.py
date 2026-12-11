"""只为浏览器测试写入临时成果并发出合成原生收据，不是模型成功证明。"""
import json
from pathlib import Path
import sys

Path("organization-result.txt").write_text("actual browser fixture artifact", encoding="utf-8")
print(json.dumps({"type": "result", "subtype": "success", "is_error": False,
                  "session_id": "organization-browser-" + sys.argv[1],
                  "result": "合成测试子进程已在临时工作空间写入 organization-result.txt"}, ensure_ascii=False), flush=True)
