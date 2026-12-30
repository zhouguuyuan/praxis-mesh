"""协调 CLI 的真实临时目录回归；使用已登记的 Workspace，也不启动 Runtime。"""
import io
import json
import sys

from praxismesh.cli import main


def run_coordinate(monkeypatch, home, cwd, action, payload):
    monkeypatch.setattr(
        sys,
        "stdin",
        io.StringIO("" if payload is None else json.dumps(payload)),
    )
    return main([
        "--data-home", str(home), "coordinate", action,
        "--cwd", str(cwd),
    ])


def read_result(capsys):
    captured = capsys.readouterr()
    assert not captured.err
    return json.loads(captured.out), captured.out


def test_coordinate_cli_claim_conflict_status_release_and_reclaim(tmp_path, monkeypatch, capsys):
    home = tmp_path / "state"
    cwd = tmp_path / "project"
    (cwd / "src").mkdir(parents=True)
    (cwd / "src" / "a.py").write_text("pass\n", encoding="utf-8")
    assert main(["--data-home", str(home), "workspace", "attach", str(cwd)]) == 0
    read_result(capsys)
    owner_a = "0123456789abcdef0123456789abcdef"
    owner_b = "fedcba9876543210fedcba9876543210"
    claim_a = {"owner": owner_a, "paths": ["src/a.py"], "topic": "shared", "note": "editing"}
    claim_b = {"owner": owner_b, "paths": ["src/a.py"], "topic": "shared", "note": "waiting"}

    assert run_coordinate(monkeypatch, home, cwd, "claim", claim_a) == 0
    result, output = read_result(capsys)
    assert result["status"] == "claimed"
    assert owner_a not in output

    assert run_coordinate(monkeypatch, home, cwd, "claim", claim_b) == 2
    result, output = read_result(capsys)
    assert result["status"] == "conflict"
    assert owner_a not in output and owner_b not in output

    # status must not consume stdin, even when stdin is not valid JSON.
    monkeypatch.setattr(sys, "stdin", io.StringIO("not-json"))
    assert main(["--data-home", str(home), "coordinate", "status", "--cwd", str(cwd)]) == 0
    result, output = read_result(capsys)
    assert result["status"] == "ok"
    assert "src/a.py" in output
    assert owner_a not in output and owner_b not in output

    assert run_coordinate(monkeypatch, home, cwd, "release", {"owner": owner_a, "note": "done"}) == 0
    result, output = read_result(capsys)
    assert result["status"] == "released"
    assert owner_a not in output

    assert run_coordinate(monkeypatch, home, cwd, "claim", claim_b) == 0
    result, output = read_result(capsys)
    assert result["status"] == "claimed"
    assert owner_b not in output


def test_sync_conflict_keeps_inbox_on_stdout(tmp_path, monkeypatch, capsys):
    home, cwd = tmp_path / 'home', tmp_path / 'project'
    cwd.mkdir()
    assert main(['--data-home', str(home), 'workspace', 'attach', str(cwd)]) == 0
    read_result(capsys)
    a = dict(owner='a' * 32, session='b' * 32, busy=False)
    b = dict(owner='c' * 32, session='d' * 32, busy=False)
    claim = dict(action='claim', paths=['a.py'])
    assert run_coordinate(monkeypatch, home, cwd, 'sync', a) == 0
    recipient = read_result(capsys)[0]['id']
    assert run_coordinate(monkeypatch, home, cwd, 'sync', dict(b, operation=claim)) == 0
    read_result(capsys)
    tell = dict(action='tell', to=recipient, text='coordinate first')
    assert run_coordinate(monkeypatch, home, cwd, 'sync', dict(b, operation=tell)) == 0
    read_result(capsys)
    assert run_coordinate(monkeypatch, home, cwd, 'sync', dict(a, operation=claim)) == 2
    reply, stdout = read_result(capsys)
    assert reply['status'] == 'conflict' and reply['operation']['conflict_count'] == 1
    assert reply['inbox'][0]['text'] == tell['text'] and a['owner'] not in stdout


def test_coordinate_cli_rejects_invalid_json_without_echoing_input(tmp_path, monkeypatch, capsys):
    home = tmp_path / "state"
    cwd = tmp_path / "project"
    cwd.mkdir()
    secret = "0123456789abcdef0123456789abcdef"
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"owner": "' + secret + '"'))

    assert main(["--data-home", str(home), "coordinate", "claim", "--cwd", str(cwd)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "coordinate stdin" in captured.err
    assert secret not in captured.err
