"""Installed-package end-to-end fixture: does not load the source Platform or start Vite / Node or models."""
import os
from pathlib import Path
import sys
import tempfile

site = Path(os.environ["PRAXISMESH_INSTALLED_SITE"]).resolve(strict=True)
sys.path.insert(0, str(site))
import praxismesh

if not Path(praxismesh.__file__).resolve().is_relative_to(site):
    raise RuntimeError("praxismesh must be consumed from the explicit standalone install directory; source fallback is not allowed")

import uvicorn
from praxismesh.server import create_app

with tempfile.TemporaryDirectory(prefix="praxismesh-installed-browser-state-") as home:
    app = create_app(home, token="browser-integration-test-only")
    if not app.state.web_workbench["enabled"]:
        raise RuntimeError("The installed package does not include a built workbench; run prepare_web first, then build and install wheel")
    print("Test installed workbench:", praxismesh.__file__, flush=True)
    uvicorn.run(app, host="127.0.0.1", port=58766, log_level="warning")
