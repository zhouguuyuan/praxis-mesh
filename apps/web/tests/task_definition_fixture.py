"""合成原生程序：回报实际收到的 Task 定义，不调用模型或访问项目。"""
import json
import sys

task, _ = json.JSONDecoder().raw_decode(sys.argv[1].split("任务：", 1)[1])
print(json.dumps({"type": "result", "subtype": "success", "is_error": False,
                  "session_id": "browser-definition-" + sys.argv[2],
                  "result": json.dumps({"received_task": task}, ensure_ascii=False)},
                 ensure_ascii=False), flush=True)
