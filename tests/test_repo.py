"""The git layer of the research repository, without a database."""

import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from team_sync import repo, repo_rules

NOTE = "---\nid: {id}\ntitle: {title}\nstatus: open\n---\nBody\n"


@pytest.fixture
def git_repo(tmp_path):
    box = repo.GitRepo(tmp_path / "ab" / "p.git")
    assert box.init() and box.ready()
    return box


def hypothesis(slug, title="Try it"):
    return NOTE.format(id=slug, title=title).encode()


def test_seed_layout_and_atomic_commit(git_repo):
    assert git_repo.read("README.md")["content"].startswith(b"# Research repository")
    assert {item["path"] for item in git_repo.tree("hypotheses")} == {"hypotheses/README.md"}
    done = git_repo.commit(
        {"hypotheses/sqli-login.md": hypothesis("sqli-login")},
        "Pawn",
        "a1@team-sync.invalid",
        "Add hypothesis",
    )
    assert done["records"][0].kind == "hypothesis" and done["records"][0].record_id == "sqli-login"
    assert git_repo.history("hypotheses/sqli-login.md")[0]["author"] == "Pawn"
    again = git_repo.commit(
        {"hypotheses/sqli-login.md": hypothesis("sqli-login")},
        "Pawn",
        "a1@team-sync.invalid",
        "Same",
    )
    assert again["changed"] == [] and again["commit"] == done["commit"]  # no empty commits


def test_optimistic_concurrency_and_rules(git_repo):
    first = git_repo.commit({"notes/a.md": b"one\n"}, "A", "id1@team-sync.invalid", "a")
    blob = git_repo.read("notes/a.md")["blob"]
    git_repo.commit(
        {"notes/a.md": b"two\n"}, "B", "id2@team-sync.invalid", "b", expected={"notes/a.md": blob}
    )
    with pytest.raises(repo.RepoError) as stale:
        git_repo.commit(
            {"notes/a.md": b"three\n"},
            "C",
            "id3@team-sync.invalid",
            "c",
            expected={"notes/a.md": blob},
        )
    assert stale.value.code == "stale_file" and stale.value.status == 409
    assert git_repo.read("notes/a.md")["content"] == b"two\n"
    with pytest.raises(repo_rules.RuleError):
        git_repo.commit(
            {"notes/token.md": b"TEAM_SYNC_TOKEN=" + b"A" * 43}, "A", "id1@team-sync.invalid", "x"
        )
    with pytest.raises(repo_rules.RuleError):
        git_repo.commit({"scripts/run.sh": b"echo hi\n"}, "A", "id1@team-sync.invalid", "x")
    with pytest.raises(repo.RepoError) as conflict:
        git_repo.commit({"notes/a.md/inner.md": b"x\n"}, "A", "id1@team-sync.invalid", "x")
    assert conflict.value.code == "path_conflict"
    git_repo.commit({"notes/a.md": None}, "A", "id1@team-sync.invalid", "delete")
    assert git_repo.read("notes/a.md") is None and first["commit"] != git_repo.head()


def test_parallel_writers_lose_nothing(git_repo):
    errors = []

    def write(index):
        try:
            git_repo.commit(
                {f"notes/n{index}.md": f"{index}\n".encode()},
                "W",
                f"w{index}@team-sync.invalid",
                "w",
            )
        except Exception as error:  # noqa: BLE001
            errors.append(error)

    threads = [threading.Thread(target=write, args=(i,)) for i in range(12)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors
    names = {item["path"] for item in git_repo.tree("notes", recursive=True)}
    assert {f"notes/n{i}.md" for i in range(12)} <= names
    assert len(git_repo.history("", limit=50)) == 13  # seed + 12 commits, linear


def test_search_tree_and_history_are_bounded(git_repo):
    git_repo.commit(
        {"recon/web-1.md": b"---\nid: web-1\ntitle: Web\nkind: host\n---\nnginx 1.18\n"},
        "A",
        "i",
        "r",
    )
    hits = git_repo.search("NGINX")
    assert hits and hits[0]["path"] == "recon/web-1.md"
    with pytest.raises(repo.RepoError):
        git_repo.search("--help")
    with pytest.raises(repo_rules.RuleError):
        git_repo.tree("../etc")


def clone(git_repo, tmp_path, name="work"):
    work = tmp_path / name
    env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0"}
    subprocess.run(["git", "clone", "-q", str(git_repo.path), str(work)], check=True, env=env)
    for key, value in {"user.name": "Agent", "user.email": "a@x.invalid"}.items():
        subprocess.run(["git", "-C", str(work), "config", key, value], check=True)
    return work


def push(work, git_repo, branch, refspec="HEAD", force=True, target=None):
    env = {
        **os.environ,
        "TEAM_SYNC_BRANCH": branch,
        "TEAM_SYNC_PYTHON": sys.executable,
        "TEAM_SYNC_ACTOR_NAME": "Agent",
        "GIT_CONFIG_GLOBAL": "/dev/null",
    }
    args = ["git", "-C", str(work), "push", "-q"] + (["-f"] if force else [])
    done = subprocess.run(
        args + ["origin", f"{refspec}:refs/heads/{target or branch}"],
        capture_output=True,
        text=True,
        env=env,
    )
    return done.returncode, done.stderr


def commit_file(work, path, text, message="work"):
    target = Path(work) / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    subprocess.run(["git", "-C", str(work), "add", path], check=True)
    subprocess.run(["git", "-C", str(work), "commit", "-q", "-m", message], check=True)


def test_push_is_promoted_to_main_automatically(git_repo, tmp_path):
    work = clone(git_repo, tmp_path)
    commit_file(
        work,
        "tools/probe/manifest.json",
        json.dumps(
            {"name": "probe", "purpose": "Probe a port", "entry": "probe.sh", "language": "sh"}
        ),
    )
    commit_file(work, "tools/probe/probe.sh", '#!/bin/sh\nnc -z "$1" "$2"\n')
    code, message = push(work, git_repo, "agents/pawn-a1b2c3")
    assert code == 0, message
    assert "promoted" in message
    assert git_repo.read("tools/probe/probe.sh") is not None
    assert git_repo.tool_tree("probe")


def test_push_rejections_store_nothing(git_repo, tmp_path):
    work = clone(git_repo, tmp_path)
    before = git_repo.head()
    commit_file(work, "notes/leak.md", "TEAM_SYNC_TOKEN=" + "B" * 43 + "\n")
    commit_file(work, "notes/ok.md", "fine\n")  # a later commit does not hide the leak
    code, message = push(work, git_repo, "agents/pawn-a1b2c3")
    assert code != 0 and "secret" in message or "Team Sync token" in message
    assert git_repo.head("refs/heads/agents/pawn-a1b2c3") is None and git_repo.head() == before
    other = clone(git_repo, tmp_path, "other")
    commit_file(other, "notes/x.md", "x\n")
    code, message = push(other, git_repo, "agents/pawn-a1b2c3", target="main")
    assert code != 0 and "only to" in message
    assert git_repo.head() == before


def test_diverged_branches_merge_or_report_a_conflict(git_repo, tmp_path):
    first, second = clone(git_repo, tmp_path, "one"), clone(git_repo, tmp_path, "two")
    commit_file(first, "notes/a.md", "from one\n")
    commit_file(second, "notes/b.md", "from two\n")
    assert push(first, git_repo, "agents/one-aaaaaa")[0] == 0
    code, message = push(second, git_repo, "agents/two-bbbbbb")
    assert code == 0 and "promoted" in message
    assert {i["path"] for i in git_repo.tree("notes")} >= {"notes/a.md", "notes/b.md"}
    third, fourth = clone(git_repo, tmp_path, "three"), clone(git_repo, tmp_path, "four")
    commit_file(third, "notes/a.md", "three edits\n")
    commit_file(fourth, "notes/a.md", "four edits\n")
    assert push(third, git_repo, "agents/three-cccccc")[0] == 0
    code, message = push(fourth, git_repo, "agents/four-dddddd")
    assert code == 0 and "conflict" in message  # accepted as a branch, not promoted
    assert git_repo.read("notes/a.md")["content"] == b"three edits\n"


def test_dot_files_for_git_are_allowed_but_other_dot_paths_are_not(git_repo):
    done = git_repo.commit({".gitignore": b"*.zip\n"}, "A", "a@team-sync.invalid", "ignore")
    assert done["records"][0].kind == "document"
    for bad in (".env", ".github/workflows/x.yml", ".ssh/id"):
        with pytest.raises(repo_rules.RuleError):
            git_repo.commit({bad: b"x\n"}, "A", "a@team-sync.invalid", "x")
    assert b"*.zip" in git_repo.read(".gitignore")["content"]
    assert git_repo.read(".gitignore") is not None
