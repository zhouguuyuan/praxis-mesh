"""浏览器测试专有的合成原生输出程序；只读取显式 argv 数据，不访问工程或调用模型。"""
import json
import sys


task, _ = json.JSONDecoder().raw_decode(sys.argv[1].split("任务：", 1)[1])
request = json.loads(task["context"])["request"]
payload = request["payload"]
if request["tier"] == "sub":
    output = {"region_id": payload["region"]["id"], "summary": "合成测试：局部模块职责。",
              "source_paths": [file["path"] for file in payload["files"]], "dependencies": [], "risks": []}
else:
    modules = payload["module_summaries"]
    paths = [path for module in modules for path in module["source_paths"]]
    output = {"summary": "合成测试：全局功能区划。", "source_paths": paths,
              "areas": [{"name": "合成测试功能区", "responsibility": "合成测试职责，不是真实模型理解。",
                         "region_ids": [module["region_id"] for module in modules],
                         "source_paths": paths, "risks": []}], "dependencies": []}
print(json.dumps({"type": "result", "subtype": "success", "is_error": False,
                  "session_id": "browser-semantic-fixture-" + sys.argv[2],
                  "result": json.dumps(output, ensure_ascii=False)}, ensure_ascii=False), flush=True)
