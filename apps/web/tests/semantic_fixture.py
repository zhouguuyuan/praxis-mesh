"""Synthetic native output program dedicated to browser tests; reads only explicit argv data and does not access the project or call models."""
import json
import sys


task, _ = json.JSONDecoder().raw_decode(sys.argv[1].split("Task:", 1)[1])
request = json.loads(task["context"])["request"]
payload = request["payload"]
if request["tier"] == "sub":
    output = {"region_id": payload["region"]["id"], "summary": "Synthetic test: local module responsibility.",
              "source_paths": [file["path"] for file in payload["files"]], "dependencies": [], "risks": []}
else:
    modules = payload["module_summaries"]
    paths = [path for module in modules for path in module["source_paths"]]
    output = {"summary": "Synthetic test: global functional regions.", "source_paths": paths,
              "areas": [{"name": "Synthetic test functional region", "responsibility": "Synthetic test responsibility, not real model understanding.",
                         "region_ids": [module["region_id"] for module in modules],
                         "source_paths": paths, "risks": []}], "dependencies": []}
print(json.dumps({"type": "result", "subtype": "success", "is_error": False,
                  "session_id": "browser-semantic-fixture-" + sys.argv[2],
                  "result": json.dumps(output, ensure_ascii=False)}, ensure_ascii=False), flush=True)
