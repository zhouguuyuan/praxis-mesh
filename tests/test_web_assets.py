"""Build candidate → Python package → same-origin workbench, without downloads/Node/Runtime launches."""
import json
from pathlib import Path
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from praxismesh import web_assets
from praxismesh.server import create_app


@pytest.fixture
def bundle(tmp_path):
    project = tmp_path / "web"
    dist = project / "dist"
    (dist / "assets" / "chunks").mkdir(parents=True)
    (dist / "index.html").write_text('<!doctype html><div>fixture-workbench</div><script type="module" src="/assets/app.js"></script>')
    (dist / "assets" / "app.js").write_text('document.body.dataset.fixture="yes";')
    (dist / "assets" / "chunks" / "extra.js").write_text("export const fixture=1;")
    (project / "package-lock.json").write_text(json.dumps({"packages": {
        "": {"name": "fixture-only"},
        "node_modules/fixture-runtime": {"version": "1.0", "license": "MIT"},
        "node_modules/fixture-dev": {"version": "1.0", "dev": True},
    }}))
    dependency = project / "node_modules" / "fixture-runtime"
    dependency.mkdir(parents=True)
    (dependency / "LICENSE").write_text("Synthetic fixture license text; not a real third-party record.")
    package = tmp_path / "candidate" / "src" / "praxismesh"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    return dist, package


def test_prepare_explicit_candidate_retains_licenses_and_regenerates_only_owned_output(bundle):
    dist, package = bundle
    result = web_assets.prepare_web_bundle(dist, package)
    root = package / "_web"
    assert result["node_started"] is False and result["model_calls"] == 0
    assert (root / "assets" / "chunks" / "extra.js").is_file()
    assert "Synthetic fixture license" in (root / "assets" / "third-party-licenses.txt").read_text()
    assert "fixture-dev" not in (root / "assets" / "third-party-licenses.txt").read_text()
    (dist / "assets" / "app.js").write_text("export const changed=1;")
    web_assets.prepare_web_bundle(dist, package)
    assert (root / "assets" / "app.js").read_text() == "export const changed=1;"


def test_unmarked_target_is_preserved(bundle):
    dist, package = bundle
    destination = package / "_web"
    destination.mkdir()
    (destination / "user.txt").write_text("do not delete")
    with pytest.raises(ValueError, match="retain it"):
        web_assets.prepare_web_bundle(dist, package)
    assert (destination / "user.txt").read_text() == "do not delete"


@pytest.mark.parametrize("problem", ["symlink", "nonpublic", "missing_license"])
def test_failed_prepare_preserves_previous_bundle(bundle, problem):
    dist, package = bundle
    web_assets.prepare_web_bundle(dist, package)
    old = (package / "_web" / "index.html").read_bytes()
    if problem == "symlink":
        (dist / "assets" / "escape.js").symlink_to(dist / "index.html")
    elif problem == "nonpublic":
        (dist / "private.json").write_text("not for publication")
    else:
        (dist.parent / "node_modules" / "fixture-runtime" / "LICENSE").unlink()
    with pytest.raises(ValueError):
        web_assets.prepare_web_bundle(dist, package)
    assert (package / "_web" / "index.html").read_bytes() == old


@pytest.mark.parametrize("version,reference,present", [("1.0.0", True, True), ("1.0.1", True, False), ("1.0.0", False, False)])
def test_missing_compiler_license_uses_only_verified_exact_version_reference(bundle, version, reference, present):
    dist, package = bundle
    project = dist.parent
    lock = json.loads((project / "package-lock.json").read_text())
    lock["packages"]["node_modules/react-compiler-runtime"] = {"version": version, "license": "MIT"}
    (project / "package-lock.json").write_text(json.dumps(lock))
    (project / "node_modules/react-compiler-runtime").mkdir()
    if reference:
        source = Path(__file__).resolve().parents[1] / "apps/web/licenses/react-compiler-runtime-1.0.0.LICENSE"
        destination = project / "licenses" / source.name
        destination.parent.mkdir()
        destination.write_bytes(source.read_bytes())
    if present:
        web_assets.prepare_web_bundle(dist, package)
        included = (package / "_web/assets/third-party-licenses.txt").read_text()
        assert "react-compiler-runtime @ 1.0.0" in included
        assert "Copyright (c) Meta Platforms, Inc. and affiliates." in included
    else:
        with pytest.raises(ValueError, match="Missing .*react-compiler-runtime"):
            web_assets.prepare_web_bundle(dist, package)
        assert not (package / "_web").exists()


def test_fixed_assets_are_public_but_api_auth_host_origin_and_404_are_preserved(bundle, monkeypatch, tmp_path):
    dist, package = bundle
    web_assets.prepare_web_bundle(dist, package)
    root = package / "_web"
    (root / "private.json").write_text("private bundle sibling sentinel")
    (root / "assets" / ".hidden").write_text("hidden asset sentinel")
    outside = tmp_path / "secret.txt"
    outside.write_text("outside bundle sentinel")
    (root / "assets" / "escape.js").symlink_to(outside)
    monkeypatch.setattr(web_assets, "__file__", str(package / "web_assets.py"))
    token = "fixture-bearer-never-in-html"
    app = create_app(tmp_path / "state", token=token)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        page = client.get("/")
        assert page.status_code == 200, page.text
        assert "fixture-workbench" in page.text and token not in page.text
        assert client.head("/").status_code == 200
        assert client.get("/index.html").status_code == 200
        assert client.get("/assets/app.js").status_code == 200
        assert client.get("/assets/chunks/extra.js").status_code == 200
        assert client.get("/api/capabilities").status_code == 401
        authorized = {"Authorization": "Bearer " + token}
        capabilities = client.get("/api/capabilities", headers=authorized)
        assert capabilities.status_code == 200, capabilities.text
        assert capabilities.json()["capabilities"]["web_workbench"]["enabled"] is True
        assert client.get("/api/nonexistent", headers=authorized).status_code == 404
        for path in ("/private.json", "/assets/.hidden", "/assets/escape.js", "/assets/missing.js", "/missing"):
            response = client.get(path)
            assert response.status_code == 404, (path, response.text)
            assert "sentinel" not in response.text and "fixture-workbench" not in response.text
        assert client.post("/").status_code == 404
        for path in ("/assets/app.js", "/api/nonexistent"):
            with pytest.raises(WebSocketDisconnect) as closed:
                with client.websocket_connect(path):
                    pytest.fail("Static resources/nonexistent APIs must not upgrade to WebSocket")
            assert closed.value.code == 1008
        assert client.get("/", headers={"Host": "attacker.invalid"}).status_code == 403
        assert client.get("/assets/app.js", headers={"Origin": "https://attacker.invalid"}).status_code == 403


def test_missing_bundle_has_actionable_failure_without_cwd_discovery(tmp_path, monkeypatch):
    monkeypatch.setattr(web_assets, "__file__", str(tmp_path / "not-bundled" / "web_assets.py"))
    app = create_app(tmp_path / "state", token="fixture-only")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        response = client.get("/")
        assert response.status_code == 503, response.text
        assert response.json()["code"] == "workbench_not_bundled"
        assert "prepare_web.py" in response.json()["detail"]
        assert client.get("/api/capabilities").status_code == 401


def test_prepare_cli_isolated_python_needs_no_optional_packages(bundle, tmp_path):
    dist, package = bundle
    entry = Path(__file__).resolve().parents[1] / "tools" / "prepare_web.py"
    result = subprocess.run([sys.executable, "-I", "-S", str(entry), "--dist", str(dist),
                             "--package-root", str(package)], cwd=tmp_path,
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["node_started"] is False
    assert (package / "_web" / "index.html").is_file()
