#!/usr/bin/env python3
"""离线协议示例，不调用模型、不判断代码质量、不模拟真实用量。"""
import json
import sys

request = json.load(sys.stdin)
properties = request["output_schema"].get("properties", {})
if "retention_days" in properties:
    output = {"retention_days": 14}
else:
    output = {"summary": "离线示例已收到审查输入；未进行真实 AI 审查", "findings": []}
print(json.dumps({"output": output, "provider": "local-fixture", "model": None, "usage": None, "cost_usd": None}, ensure_ascii=False))
