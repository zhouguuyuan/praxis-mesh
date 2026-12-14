"""Synthetic native program: reports the Task definition actually received; does not call models or access the project."""
import json
import sys

task, _ = json.JSONDecoder().raw_decode(sys.argv[1].split("Task:", 1)[1])
print(json.dumps({"type": "result", "subtype": "success", "is_error": False,
                  "session_id": "browser-definition-" + sys.argv[2],
                  "result": json.dumps({"received_task": task}, ensure_ascii=False)},
                 ensure_ascii=False), flush=True)
