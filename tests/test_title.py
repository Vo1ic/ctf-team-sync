"""The MCP process sets the host's terminal title; an agent's printf cannot."""

import os
import pty
import subprocess
import sys

from team_sync import title


def read_available(master):
    import select

    data = b""
    while select.select([master], [], [], 0.3)[0]:
        data += os.read(master, 4096)
    return data.decode()


def test_sequences_cover_common_terminals_and_strip_control_characters():
    text = title.sequences("HTB Handler · Vo1ic-Bars_cper\x1b[31m\n")
    assert "\x1b]0;HTB Handler · Vo1ic-Bars_cper[31m\x07" in text  # injected escape removed
    assert "\x1b]30;" in text and "\x1bk" in text and "\x1b]2;" in text
    assert "\n" not in text.replace("\x1b\\", "")


def test_title_is_written_to_the_terminal_of_an_ancestor():
    master, slave = pty.openpty()
    try:
        assert title.set_title("HTB Handler · Pawn", device=os.ttyname(slave)) == os.ttyname(slave)
        assert "HTB Handler · Pawn" in read_available(master)
        # A child whose own stdio are pipes still finds the terminal through its parent.
        inner = "import team_sync.title as t; print(t.host_tty())"
        code = (
            "import subprocess, sys; print(subprocess.run("
            f"[sys.executable, '-c', {inner!r}], capture_output=True, text=True).stdout.strip())"
        )
        done = subprocess.run(
            [sys.executable, "-c", code], stdin=slave, stdout=subprocess.PIPE,
            stderr=slave, text=True,
        )  # fmt: skip
        assert done.stdout.strip() == os.ttyname(slave)
    finally:
        os.close(master)
        os.close(slave)


def test_no_terminal_or_opt_out_means_no_write(monkeypatch):
    assert title.set_title("x", device="/nonexistent/tty") is None
    monkeypatch.setenv("TEAM_SYNC_NO_TITLE", "1")
    assert title.set_title("x") is None


def test_remember_keys_the_title_by_terminal_device(tmp_path, monkeypatch):
    monkeypatch.setenv("TEAM_SYNC_STATE_DIR", str(tmp_path))
    monkeypatch.delenv("TEAM_SYNC_NO_TITLE", raising=False)
    path = title.remember("HTB Handler · Vo1ic-Volt_ufiz\x1b[0m", "/dev/pts/7")
    assert path == tmp_path / "titles" / "dev_pts_7.txt"
    assert path.read_text() == "HTB Handler · Vo1ic-Volt_ufiz[0m\n"
    assert path.stat().st_mode & 0o777 == 0o600
    assert title.remember("x", None) is None


def test_opencode_plugin_renames_the_session_and_leaves_subagents_alone(tmp_path):
    import json
    import shutil

    import pytest

    from team_sync import opencode_plugin

    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    plugin = tmp_path / "plugin.mjs"
    plugin.write_text(opencode_plugin.PLUGIN, encoding="utf-8")
    titles = tmp_path / "title.txt"
    titles.write_text("HTB Handler · Vo1ic-Volt_ufiz\n", encoding="utf-8")
    script = tmp_path / "run.mjs"
    script.write_text(
        f"""
import {{ TeamSyncTitle }} from {json.dumps(str(plugin))};
const calls = [];
const client = {{ session: {{
  update: async (x) => {{ calls.push(["update", x.path.id, x.body.title]); }},
  get: async () => ({{ data: {{ title: "Generated title" }} }}),
}} }};
const hooks = await TeamSyncTitle({{ client }});
const fire = (type, properties) => hooks.event({{ event: {{ type, properties }} }});
const ours = "HTB Handler · Vo1ic-Volt_ufiz";
await fire("session.created", {{ info: {{ id: "s1", title: "New session" }} }});
await fire("session.updated", {{ info: {{ id: "s1", title: "Generated" }} }});
await fire("session.updated", {{ info: {{ id: "s1", title: ours }} }});
await fire("session.updated", {{ info: {{ id: "sub", title: "x", parentID: "s1" }} }});
await fire("session.idle", {{ sessionID: "s2" }});
console.log(JSON.stringify(calls));
""",
        encoding="utf-8",
    )
    done = subprocess.run(
        [node, str(script)],
        capture_output=True,
        text=True,
        env={**os.environ, "TEAM_SYNC_TITLE_FILE": str(titles)},
    )
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == [
        ["update", "s1", "HTB Handler · Vo1ic-Volt_ufiz"],  # created
        ["update", "s1", "HTB Handler · Vo1ic-Volt_ufiz"],  # opencode regenerated its own title
        ["update", "s2", "HTB Handler · Vo1ic-Volt_ufiz"],  # idle event: title looked up first
    ]  # already correct -> no call; subagent session untouched
