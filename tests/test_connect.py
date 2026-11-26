"""connect writes the MCP config where the host reads it by itself."""

import json
import tomllib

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
