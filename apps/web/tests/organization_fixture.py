"""Writes temporary deliverables and emits a synthetic native receipt for browser tests only; this is not proof of model success."""
import json
from pathlib import Path
import sys

Path("organization-result.txt").write_text("actual browser fixture artifact", encoding="utf-8")
print(json.dumps({"type": "result", "subtype": "success", "is_error": False,
                  "session_id": "organization-browser-" + sys.argv[1],
                  "result": "Synthetic test subprocess wrote organization-result.txt in the temporary workspace"}, ensure_ascii=False), flush=True)
