"""connect writes the MCP config where the host reads it by itself."""

import json
import tomllib
from pathlib import Path

import pytest

from team_sync import identity, setup_cli

AGENT_MAIN = "import sys; from team_sync.agent import main; sys.exit(main())"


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
            [
                sys.executable,
                "-c",
                AGENT_MAIN,
                *args,
            ],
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
            [sys.executable, "-c", AGENT_MAIN, "init-project",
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


def resolved(project_id, name, **extra):
    return identity.Resolved(
        url="http://127.0.0.1:1",
        project_id=project_id,
        token="t",
        actor={"id": "a1", "name": "Agent", "kind": "agent", "role": "worker"},
        access_file="/some/access.json",
        source="direct",
        project_name=name,
        **extra,
    )


def test_a_folder_marker_blocks_a_session_bound_to_another_project(tmp_path, monkeypatch):
    folder = tmp_path / "handler"
    (folder / "deep" / "er").mkdir(parents=True)
    identity.write_marker(folder, "p-handler", "HTB Handler", "http://x")
    lviv = resolved("p-lviv", "CTF Lviv 2026")
    problem = lviv.project_check(folder / "deep" / "er")  # found from a nested folder
    assert problem["code"] == "project_mismatch"
    assert (
        problem["expected_project"] == "HTB Handler"
        and problem["actual_project"] == "CTF Lviv 2026"
    )
    assert (
        problem["access_file"] == "/some/access.json" and problem["access_file_source"] == "direct"
    )
    assert problem["folder_marker"].endswith(identity.MARKER)
    assert resolved("p-handler", "HTB Handler").project_check(folder) is None
    assert lviv.project_check(tmp_path / "elsewhere") is None  # nothing recorded: no opinion
    monkeypatch.chdir(folder)
    assert "project_mismatch" in lviv.public()  # whoami shows it too


def test_mcp_tools_refuse_to_touch_data_under_a_mismatch(tmp_path, monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from mcp.server.fastmcp.exceptions import ToolError

    from team_sync import mcp

    identity.write_marker(tmp_path, "p-handler", "HTB Handler", "http://x")
    monkeypatch.chdir(tmp_path)
    calls = []

    class Http:
        async def request(self, *args, **kwargs):
            calls.append(args)

    class Bridge:
        resolved = resolved("p-lviv", "CTF Lviv 2026")

        async def connect(self, force=False):
            return Http()

    ctx = SimpleNamespace(request_context=SimpleNamespace(lifespan_context={"bridge": Bridge()}))
    with pytest.raises(ToolError, match="project_mismatch"):
        asyncio.run(mcp.request(ctx, "GET", "agent-context"))
    assert calls == []  # not a single request reached the server


def test_mcp_get_accepts_a_query_parameter_called_path(monkeypatch):
    import asyncio

    from team_sync import mcp

    seen = {}

    async def fake_request(ctx, method, path, **kwargs):
        seen.update(method=method, path=path, params=kwargs["params"])
        return SimpleNamespace(is_error=False, json=lambda: {"ok": True}, status_code=200)

    from types import SimpleNamespace

    monkeypatch.setattr(mcp, "request", fake_request)
    asyncio.run(mcp.get(None, "repo/tree", path="notes", recursive=True))
    assert seen["path"] == "repo/tree" and seen["params"] == {"path": "notes", "recursive": True}


def test_connect_all_hosts_records_the_project_and_doctor_finds_wrong_pins(
    tmp_path, live_server, monkeypatch
):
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
            [sys.executable, "-c", AGENT_MAIN, *args],
            capture_output=True, text=True, env=env, cwd=tmp_path,
        )  # fmt: skip

    def create(name):
        done = cli("init-project", "--url", live_server, "--name", name, "--owner", "Vo1ic",
                   "--out", str(tmp_path / "access"))  # fmt: skip
        assert done.returncode == 0, done.stderr
        return tmp_path / "access" / identity.slugify(name) / "owner.json"

    old, new = create("Old Lviv"), create("HTB Handler")
    workspace = tmp_path / "CTF"
    folder = workspace / "challenges" / "handler"
    (workspace / ".codex").mkdir(parents=True)
    (workspace / ".codex" / "config.toml").write_text(
        f'[mcp_servers.team-sync.env]\nTEAM_SYNC_ACCESS_FILE = "{old}"\n'
    )
    # Before connect: codex would silently inherit the workspace pin (the real incident).
    folder.mkdir(parents=True)
    done = cli("doctor", "--dir", str(folder))
    assert "no team-sync config" not in done.stdout.split("codex")[1].split("\n")[0]
    done = cli("--access-file", str(new), "connect", "--host", "all", "--dir", str(folder))
    assert done.returncode == 0, done.stderr
    for relative in (
        "opencode.json",
        ".mcp.json",
        ".codex/config.toml",
        identity.MARKER,
        ".opencode/plugins/team-sync-title.js",
    ):
        assert (folder / relative).exists(), relative
    assert "WARNING" in done.stdout and "codex" in done.stdout  # the parent pin is reported
    report = cli("doctor", "--dir", str(folder))
    assert report.returncode == 0 and "WRONG" not in report.stdout
    assert report.stdout.count("ok, project") == 3
    # Remove this folder's codex config again: the inherited pin is now the effective one.
    (folder / ".codex" / "config.toml").unlink()
    broken = cli("doctor", "--dir", str(folder))
    assert broken.returncode == 1 and "WRONG PROJECT" in broken.stdout


def test_git_credential_helper_gives_only_this_identitys_token(tmp_path, live_server):
    import os
    import subprocess
    import sys
    from urllib.parse import urlsplit

    import httpx

    boot = {"Authorization": "Bearer test-bootstrap-secret"}
    created = httpx.post(
        f"{live_server}/api/v1/projects", headers=boot, json={"name": "Cred", "owner_name": "Vo1ic"}
    ).json()
    base = f"{live_server}/api/v1/projects/{created['project']['id']}"
    agent = httpx.post(
        f"{base}/actors",
        headers={"Authorization": f"Bearer {created['token']}"},
        json={"name": "Pawn", "owner_id": created["actor"]["id"]},
    ).json()
    access = identity.write_private(
        tmp_path / "agent.json",
        {
            "schema_version": 1,
            "url": live_server,
            "project_id": created["project"]["id"],
            "token": agent["token"],
            "actor_id": agent["actor"]["id"],
            "name": agent["actor"]["name"],
        },
    )

    def helper(stdin):
        return subprocess.run(
            [sys.executable, "-c", AGENT_MAIN,
             "--access-file", str(access), "git-credential", "get"],
            input=stdin, capture_output=True, text=True, cwd=tmp_path,
            env={**os.environ, "HOME": str(tmp_path)},
        )  # fmt: skip

    netloc = urlsplit(live_server).netloc
    mine = helper(f"protocol=http\nhost={netloc}\n\n")
    assert f"password={agent['token']}" in mine.stdout and "username=" in mine.stdout
    assert helper("protocol=https\nhost=github.com\n\n").stdout == ""  # never leaks elsewhere
