"""Research repository over the HTTP API, with database index, tool decisions and git."""

import json
import os
import subprocess
from urllib.parse import urlsplit

from .conftest import enroll, headers, initialize

HYPOTHESIS = "---\nid: {id}\ntitle: {title}\nstatus: open\n---\nBody\n"


def research(client):
    return initialize(client, profile="research", capabilities={})


def root(project):
    return f"/api/v1/projects/{project['project']['id']}"


def write(client, project, token, changes, message="work"):
    return client.post(
        root(project) + "/repo/commit",
        headers=headers(token),
        json={"message": message, "changes": changes},
    )


def test_repository_is_only_for_research_projects(client):
    ctf = initialize(client)
    assert client.get(root(ctf) + "/repo", headers=headers(ctf["token"])).status_code == 409
    flagged = initialize(client, capabilities={"repo": True})
    assert client.get(root(flagged) + "/repo", headers=headers(flagged["token"])).status_code == 200


def test_write_read_index_search_and_stale_edit(client):
    project = research(client)
    agent = enroll(client, project, "Pawn")
    info = client.get(root(project) + "/repo", headers=headers(agent["token"])).json()
    assert (
        info["branch"].startswith("agents/Captain-Pawn-")
        and "hypotheses" in info["layout"]["folders"]
    )
    done = write(
        client,
        project,
        agent["token"],
        [
            {
                "path": "hypotheses/sqli-login.md",
                "content": HYPOTHESIS.format(id="sqli-login", title="SQLi"),
            },
            {"path": "notes/hosts.md", "content": "nginx 1.18 on the web tier\n"},
        ],
    )
    assert done.status_code == 200, done.text
    read = client.get(
        root(project) + "/repo/file",
        headers=headers(agent["token"]),
        params={"path": "notes/hosts.md"},
    ).json()
    assert read["content"].startswith("nginx") and len(read["blob"]) == 40
    records = client.get(
        root(project) + "/repo/records",
        headers=headers(agent["token"]),
        params={"kind": "hypothesis"},
    ).json()["items"]
    assert [r["record_id"] for r in records] == ["sqli-login"] and records[0]["author_id"] == agent[
        "actor"
    ]["id"]
    hits = client.get(
        root(project) + "/repo/search", headers=headers(agent["token"]), params={"q": "NGINX"}
    ).json()["hits"]
    assert hits[0]["path"] == "notes/hosts.md"
    newer = write(
        client,
        project,
        agent["token"],
        [{"path": "notes/hosts.md", "content": "v2\n", "expected_blob": read["blob"]}],
    )
    assert newer.status_code == 200
    stale = write(
        client,
        project,
        agent["token"],
        [{"path": "notes/hosts.md", "content": "v3\n", "expected_blob": read["blob"]}],
    )
    assert stale.status_code == 409 and stale.json()["code"] == "stale_file"
    rule = write(client, project, agent["token"], [{"path": "scripts/x.sh", "content": "echo\n"}])
    assert rule.status_code == 422 and rule.json()["code"] == "bad_layout"
    secret = write(
        client,
        project,
        agent["token"],
        [{"path": "notes/t.md", "content": "TEAM_SYNC_TOKEN=" + "A" * 43}],
    )
    assert secret.status_code == 422 and secret.json()["code"] == "secret"
    removed = write(
        client, project, agent["token"], [{"path": "hypotheses/sqli-login.md", "delete": True}]
    )
    assert removed.status_code == 200
    assert (
        client.get(
            root(project) + "/repo/records",
            headers=headers(agent["token"]),
            params={"kind": "hypothesis"},
        ).json()["items"]
        == []
    )
    observer = enroll(client, project, "Watcher", role="observer")
    assert (
        write(
            client, project, observer["token"], [{"path": "notes/o.md", "content": "x\n"}]
        ).status_code
        == 403
    )
    assert (
        client.get(root(project) + "/repo/tree", headers=headers(observer["token"])).status_code
        == 200
    )


def tool_files(entry="run.sh", body="#!/bin/sh\necho ok\n"):
    manifest = {"name": "probe", "purpose": "Probe", "entry": entry, "language": "sh"}
    return [
        {"path": "tools/probe/manifest.json", "content": json.dumps(manifest)},
        {"path": "tools/probe/" + entry, "content": body},
    ]


def test_shared_tools_need_a_human_and_lose_status_when_changed(client):
    project = research(client)
    agent = enroll(client, project, "Pawn")
    assert write(client, project, agent["token"], tool_files()).status_code == 200
    tools = client.get(root(project) + "/repo/tools", headers=headers(agent["token"])).json()[
        "items"
    ]
    assert tools[0]["status"] == "unverified" and tools[0]["run_automatically"] is False
    url = root(project) + "/repo/tools/probe/decision"
    assert (
        client.post(url, headers=headers(agent["token"]), json={"decision": "verified"}).status_code
        == 403
    )
    assert (
        client.post(
            url, headers=headers(project["token"]), json={"decision": "verified", "note": "read it"}
        ).status_code
        == 200
    )
    tools = client.get(root(project) + "/repo/tools", headers=headers(agent["token"])).json()[
        "items"
    ]
    assert tools[0]["status"] == "verified" and tools[0]["run_automatically"] is True
    changed = write(
        client,
        project,
        agent["token"],
        [{"path": "tools/probe/run.sh", "content": "#!/bin/sh\nrm -rf x\n"}],
    )
    assert changed.status_code == 200
    tools = client.get(root(project) + "/repo/tools", headers=headers(agent["token"])).json()[
        "items"
    ]
    assert tools[0]["status"] == "changed_since_decision" and tools[0]["run_automatically"] is False
    missing = client.post(
        root(project) + "/repo/tools/nothing/decision",
        headers=headers(project["token"]),
        json={"decision": "verified"},
    )
    assert missing.status_code == 404


def git(*args, cwd=None, env=None):
    base = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_GLOBAL": "/dev/null"}
    return subprocess.run(
        ["git", *args], cwd=cwd, env={**base, **(env or {})}, capture_output=True, text=True
    )


def remote(live_server, project, token):
    parts = urlsplit(live_server)
    return f"http://agent:{token}@{parts.netloc}/git/{project['project']['id']}.git"


def test_git_clone_and_push_over_http_promotes_to_main(client, live_server, tmp_path):
    project = research(client)
    agent = enroll(client, project, "Pawn")
    other = enroll(client, project, "Mate")
    branch = client.get(root(project) + "/repo", headers=headers(agent["token"])).json()["branch"]
    bad = git("clone", "-q", remote(live_server, project, "wrong-token"), str(tmp_path / "bad"))
    assert bad.returncode != 0
    work = tmp_path / "work"
    cloned = git("clone", "-q", remote(live_server, project, agent["token"]), str(work))
    assert cloned.returncode == 0, cloned.stderr
    identity = client.get(root(project) + "/repo", headers=headers(agent["token"])).json()[
        "git_identity"
    ]
    for key, value in {"user.name": identity["name"], "user.email": identity["email"]}.items():
        git("config", key, value, cwd=work)
    (work / "findings").mkdir(exist_ok=True)
    (work / "findings" / "weak-cookie.md").write_text(
        "---\nid: weak-cookie\ntitle: Weak cookie\nseverity: medium\nstatus: draft\n---\nEvidence\n"
    )
    git("add", ".", cwd=work)
    assert git("commit", "-q", "-m", "finding", cwd=work).returncode == 0
    wrong = git("push", "origin", "HEAD:refs/heads/main", cwd=work)
    assert wrong.returncode != 0 and "only to" in wrong.stderr
    pushed = git("push", "origin", f"HEAD:refs/heads/{branch}", cwd=work)
    assert pushed.returncode == 0, pushed.stderr
    assert "main is now" in pushed.stderr
    records = client.get(
        root(project) + "/repo/records", headers=headers(other["token"]), params={"kind": "finding"}
    ).json()["items"]
    assert [r["record_id"] for r in records] == ["weak-cookie"]
    mate = tmp_path / "mate"
    assert (
        git("clone", "-q", remote(live_server, project, other["token"]), str(mate)).returncode == 0
    )
    assert (mate / "findings" / "weak-cookie.md").exists()
    leak = work / "notes"
    leak.mkdir(exist_ok=True)
    (leak / "leak.md").write_text("Authorization: Bearer " + "x" * 30 + "\n")
    git("add", ".", cwd=work)
    git("commit", "-q", "-m", "leak", cwd=work)
    rejected = git("push", "-f", "origin", f"HEAD:refs/heads/{branch}", cwd=work)
    assert rejected.returncode != 0 and "rejected" in rejected.stderr
    again = client.get(
        root(project) + "/repo/search", headers=headers(agent["token"]), params={"q": "Bearer"}
    ).json()["hits"]
    assert again == []
    observer = enroll(client, project, "Watcher", role="observer")
    watch = tmp_path / "watch"
    assert (
        git("clone", "-q", remote(live_server, project, observer["token"]), str(watch)).returncode
        == 0
    )
    (watch / "notes").mkdir(exist_ok=True)
    (watch / "notes" / "w.md").write_text("x\n")
    git("add", ".", cwd=watch)
    git("-c", "user.name=W", "-c", "user.email=w@x.invalid", "commit", "-q", "-m", "w", cwd=watch)
    denied = git("push", "origin", "HEAD:refs/heads/agents/x", cwd=watch)
    assert denied.returncode != 0


def test_shallow_partial_clone_works_for_big_repositories(client, live_server, tmp_path):
    project = research(client)
    agent = enroll(client, project, "Pawn")
    clone = git(
        "clone", "-q", "--depth", "1", "--filter=blob:none",
        remote(live_server, project, agent["token"]), str(tmp_path / "shallow"),
    )  # fmt: skip
    assert clone.returncode == 0, clone.stderr
    assert (tmp_path / "shallow" / "SCOPE.md").exists()


def test_concurrent_http_writers_and_pushers_lose_nothing(client, live_server, tmp_path):
    import threading

    import httpx

    project = research(client)
    agents = [enroll(client, project, f"Pawn{i}") for i in range(4)]
    failures = []

    def writer(index):
        agent = agents[index % len(agents)]
        for turn in range(5):
            response = httpx.post(
                live_server + root(project) + "/repo/commit",
                headers=headers(agent["token"]),
                json={
                    "message": f"w{index}-{turn}",
                    "changes": [{"path": f"notes/w{index}-{turn}.md", "content": f"{index}\n"}],
                },
                timeout=60,
            )
            if response.status_code != 200:
                failures.append(response.text)

    def pusher(agent, name):
        work = tmp_path / name
        if git("clone", "-q", remote(live_server, project, agent["token"]), str(work)).returncode:
            failures.append("clone failed")
            return
        info = httpx.get(
            live_server + root(project) + "/repo", headers=headers(agent["token"])
        ).json()
        for key, value in {
            "user.name": info["git_identity"]["name"],
            "user.email": info["git_identity"]["email"],
        }.items():
            git("config", key, value, cwd=work)
        branch = info["branch"]
        for turn in range(3):
            (work / "notes").mkdir(exist_ok=True)
            (work / "notes" / f"{name}-{turn}.md").write_text(f"{turn}\n")
            git("add", ".", cwd=work)
            git("commit", "-q", "-m", f"{name} {turn}", cwd=work)
            done = git("push", "-f", "origin", f"HEAD:refs/heads/{branch}", cwd=work)
            if done.returncode or "main is now" not in done.stderr:
                failures.append(done.stderr)

    threads = [threading.Thread(target=writer, args=(i,)) for i in range(8)]
    threads += [threading.Thread(target=pusher, args=(agents[i], f"push{i}")) for i in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not failures, failures[:2]
    tree = client.get(
        root(project) + "/repo/tree",
        headers=headers(project["token"]),
        params={"path": "notes", "recursive": True},
    ).json()["items"]
    names = {item["path"] for item in tree}
    assert {f"notes/w{i}-{t}.md" for i in range(8) for t in range(5)} <= names
    assert {f"notes/push{i}-{t}.md" for i in range(2) for t in range(3)} <= names


def test_commits_carry_person_and_agent_and_index_follows_them(client, live_server, tmp_path):
    project = research(client)
    agent = enroll(client, project, "Pawn")
    info = client.get(root(project) + "/repo", headers=headers(agent["token"])).json()
    ident = info["git_identity"]
    assert ident["name"] == "Captain"  # the person the agent works for
    assert ident["email"].endswith("@team-sync.invalid") and "Pawn" in ident["email"]
    write(
        client,
        project,
        agent["token"],
        [{"path": "notes/by-api.md", "content": "x\n"}],
        message="by api",
    )
    log = client.get(root(project) + "/repo/history", headers=headers(agent["token"])).json()
    assert (
        log["items"][0]["author"] == "Captain"
        and log["items"][0]["agent"] == ident["email"].split("@")[0]
    )
    work = tmp_path / "w"
    assert (
        git("clone", "-q", remote(live_server, project, agent["token"]), str(work)).returncode == 0
    )
    git("config", "user.name", "Somebody Else", cwd=work)
    git("config", "user.email", "boss@corp.example", cwd=work)
    (work / "findings").mkdir(exist_ok=True)
    (work / "findings" / "faked.md").write_text(
        "---\nid: faked\ntitle: Faked\nseverity: low\nstatus: draft\n---\nx\n"
    )
    git("add", ".", cwd=work)
    git("commit", "-q", "-m", "as someone else", cwd=work)
    rejected = git("push", "origin", f"HEAD:refs/heads/{info['branch']}", cwd=work)
    assert rejected.returncode != 0 and "git config user.name 'Captain'" in rejected.stderr
    git("config", "user.name", ident["name"], cwd=work)
    git("config", "user.email", ident["email"], cwd=work)
    git("commit", "-q", "--amend", "--reset-author", "--no-edit", cwd=work)
    accepted = git("push", "origin", f"HEAD:refs/heads/{info['branch']}", cwd=work)
    assert accepted.returncode == 0, accepted.stderr
    records = client.get(
        root(project) + "/repo/records",
        headers=headers(project["token"]),
        params={"kind": "finding"},
    ).json()["items"]
    assert records[0]["record_id"] == "faked" and records[0]["author_id"] == agent["actor"]["id"]
    shortlog = git("shortlog", "-sne", "HEAD", cwd=work).stdout
    assert "Captain <" in shortlog


def test_repo_info_documents_the_schema_and_validate_is_a_dry_run(client):
    project = research(client)
    agent = enroll(client, project, "Pawn")
    info = client.get(root(project) + "/repo", headers=headers(agent["token"])).json()
    assert "hypotheses/<id>.md" in info["templates"]
    assert info["values"]["recon_kind"] == [
        "account",
        "asset",
        "host",
        "network",
        "note",
        "service",
    ]
    bad = client.post(
        root(project) + "/repo/validate",
        headers=headers(agent["token"]),
        json={
            "message": "x",
            "changes": [
                {"path": "recon/web.md", "content": "---\nid: web\ntitle: W\nkind: box\n---\n"}
            ],
        },
    )
    assert bad.status_code == 422 and "kind must be one of" in bad.text
    good = client.post(
        root(project) + "/repo/validate",
        headers=headers(agent["token"]),
        json={
            "message": "x",
            "changes": [
                {"path": "recon/web.md", "content": "---\nid: web\ntitle: W\nkind: host\n---\n"}
            ],
        },
    )
    assert good.status_code == 200 and good.json()["records"][0]["kind"] == "recon"
    tree = client.get(
        root(project) + "/repo/tree", headers=headers(agent["token"]), params={"path": "recon"}
    )
    assert [i["path"] for i in tree.json()["items"]] == ["recon/README.md"]  # nothing written
