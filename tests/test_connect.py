"""connect writes the MCP config where the host reads it by itself."""

import json
import tomllib
from pathlib import Path

import pytest

from team_sync import identity, setup_cli


def test_opencode_config_is_merged_backed_up_and_idempotent(tmp_path):
    access = tmp_path / "owner.json"
    (tmp_path / "opencode.json").write_text(json.dumps({"model": "x", "mcp": {"other": {}}}))
    target, note = setup_cli.install_mcp("opencode", access, tmp_path)
    assert note == "updated" and target == tmp_path / "opencode.json"
    data = json.loads(target.read_text())
    assert data["model"] == "x" and "other" in data["mcp"]
    server = data["mcp"]["team-sync"]
    assert server["environment"]["TEAM_SYNC_ACCESS_FILE"] == str(access)
    assert json.loads((tmp_path / "opencode.json.bak").read_text())["model"] == "x"
    assert target.stat().st_mode & 0o777 == 0o600
    assert setup_cli.install_mcp("opencode", access, tmp_path)[1] == "already configured"


def test_claude_and_codex_files(tmp_path):
    access = tmp_path / "owner.json"
    target, note = setup_cli.install_mcp("claude-code", access, tmp_path / "a")
    assert note == "created" and "team-sync" in json.loads(target.read_text())["mcpServers"]
    target, _ = setup_cli.install_mcp("codex", access, tmp_path / "b")
    assert target.parts[-2:] == (".codex", "config.toml")
    assert "team_sync" in tomllib.loads(target.read_text())["mcp_servers"]
    assert "already configured" in setup_cli.install_mcp("codex", access, tmp_path / "b")[1]


def test_unreadable_config_is_never_overwritten(tmp_path):
    (tmp_path / "opencode.json").write_text("{ not json")
    with pytest.raises(identity.IdentityError):
        setup_cli.install_mcp("opencode", tmp_path / "owner.json", tmp_path)
    assert (tmp_path / "opencode.json").read_text() == "{ not json"


def test_connect_warns_about_configs_that_pin_another_project(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("OPENCODE_CONFIG", raising=False)
    old_access = tmp_path / "old-access.json"
    old_access.write_text(json.dumps({"project_id": "old-project", "token": "x"}))
    root = tmp_path / "workspace"
    folder = root / "challenges" / "takeoff"
    folder.mkdir(parents=True)
    pinned = {"mcp": {"team-sync": {"environment": {"TEAM_SYNC_ACCESS_FILE": str(old_access)}}}}
    (root / "opencode.json").write_text(json.dumps(pinned))
    found = setup_cli.pinned_elsewhere("opencode", folder, "new-project")
    assert [(Path(i["config"]), i["project_id"]) for i in found] == [
        (root / "opencode.json", "old-project")
    ]
    assert setup_cli.pinned_elsewhere("opencode", folder, "old-project") == []  # same project
    (root / "opencode.json").write_text(
        json.dumps({"mcp": {"x": {"environment": {"TEAM_SYNC_ACCESS_FILE": "/gone.json"}}}})
    )
    missing = setup_cli.pinned_elsewhere("opencode", folder, "new-project")
    assert missing and missing[0]["project_id"] is None  # unreadable pin is reported too
    other_host = setup_cli.pinned_elsewhere("claude-code", folder, "new-project")
    assert other_host == []  # an opencode file does not affect claude-code


def test_new_project_from_scratch_lands_in_the_new_project(tmp_path, live_server, monkeypatch):
    """init-project + connect in a folder under a workspace that still pins an old project:
    the warning appears, and the folder's own config points at the NEW project."""
    import os
    import subprocess
    import sys

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("OPENCODE_CONFIG", raising=False)
    env = {
        **os.environ,
        "TEAM_SYNC_BOOTSTRAP_TOKEN": "test-bootstrap-secret",
        "HOME": str(tmp_path / "home"),
    }

    def cli(*args):
        return subprocess.run(
            [sys.executable, "-c", "from team_sync.agent import main; main()", *args],
            capture_output=True,
            text=True,
            env=env,
            cwd=tmp_path,
        )

    def create(name):
        done = cli(
            "init-project", "--url", live_server, "--name", name, "--owner", "Vo1ic",
            "--out", str(tmp_path / "access"),
        )  # fmt: skip
        assert done.returncode == 0, done.stderr
        return tmp_path / "access" / identity.slugify(name) / "owner.json"

    old_owner, new_owner = create("Old Lviv"), create("HTB Takeoff")
    old_id = json.loads(old_owner.read_text())["project_id"]
    new_id = json.loads(new_owner.read_text())["project_id"]
    assert old_id != new_id
    workspace = tmp_path / "CTF"
    workdir = workspace / "challenges" / "takeoff"
    workspace.mkdir()
    (workspace / "opencode.json").write_text(
        json.dumps(
            {"mcp": {"team-sync": {"environment": {"TEAM_SYNC_ACCESS_FILE": str(old_owner)}}}}
        )
    )
    done = cli(
        "--access-file", str(new_owner), "connect", "--host", "opencode", "--dir", str(workdir)
    )
    assert done.returncode == 0, done.stderr
    assert "WARNING" in done.stdout and str(workspace / "opencode.json") in done.stdout
    assert old_id in done.stdout and "HTB Takeoff" in done.stdout
    config = json.loads((workdir / "opencode.json").read_text())
    pinned = config["mcp"]["team-sync"]["environment"]["TEAM_SYNC_ACCESS_FILE"]
    assert json.loads(Path(pinned).read_text())["project_id"] == new_id
    clean = cli(
        "--access-file",
        str(new_owner),
        "connect",
        "--host",
        "opencode",
        "--dir",
        str(tmp_path / "elsewhere"),
    )
    assert "WARNING" not in clean.stdout


def test_init_project_can_create_a_research_project(tmp_path, live_server):
    import os
    import subprocess
    import sys

    import httpx

    env = {**os.environ, "TEAM_SYNC_BOOTSTRAP_TOKEN": "test-bootstrap-secret"}

    def create(name, *extra):
        done = subprocess.run(
            [sys.executable, "-c", "from team_sync.agent import main; main()", "init-project",
             "--url", live_server, "--name", name, "--owner", "Vo1ic",
             "--out", str(tmp_path / "access"), *extra],
            capture_output=True, text=True, env=env, cwd=tmp_path,
        )  # fmt: skip
        assert done.returncode == 0, done.stderr
        return json.loads((tmp_path / "access" / identity.slugify(name) / "owner.json").read_text())

    research = create("HTB Handler", "--profile", "research")
    plain = create("Plain CTF")

    def repo_status(access):
        return httpx.get(
            f"{live_server}/api/v1/projects/{access['project_id']}/repo",
            headers={"Authorization": f"Bearer {access['token']}"},
        ).status_code

    assert repo_status(research) == 200 and repo_status(plain) == 409
    briefing = httpx.get(
        f"{live_server}/api/v1/projects/{research['project_id']}/ctf.md",
        headers={"Authorization": f"Bearer {research['token']}"},
    ).text
    assert "Дослідження: спільний репозиторій" in briefing and "один** challenge" in briefing
