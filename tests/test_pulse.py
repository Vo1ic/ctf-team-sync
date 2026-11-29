"""new_for_you/team_changes counters, silence and quiet windows, lapsed directions,
platform problems and devices."""

import asyncio
import json
import os
import sys
from datetime import UTC, datetime, timedelta

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from team_sync import models as m
from team_sync import pulse

from .conftest import enroll, execute
from .test_notice_signals import access_file, cmd, get
from .test_review import claimed_task, inbox


def signals(client, project, who):
    return get(client, project, who["token"], "/signals")


def test_new_for_you_counts_until_the_inbox_is_read(client, project):
    me, other = enroll(client, project, "Me"), enroll(client, project, "Other")
    assert signals(client, project, me)["new_for_you"] == 0
    for index in range(2):
        note = {"recipient_id": me["actor"]["id"], "body": f"look at this {index}"}
        cmd(client, project, "message.send", note, token=other["token"])
    assert signals(client, project, me)["new_for_you"] == 2
    get(client, project, me["token"], "/attention")
    assert signals(client, project, me)["new_for_you"] == 0  # seen, even before any ack
    note = {"recipient_id": me["actor"]["id"], "body": "one more"}
    cmd(client, project, "message.send", note, token=other["token"])
    assert signals(client, project, me)["new_for_you"] == 1
    get(client, project, me["token"], "/agent-context")  # the digest showed it all
    assert signals(client, project, me)["new_for_you"] == 0
    # team_changes: what others did since my last get_context or get_board.
    cmd(client, project, "challenge.create", {"title": "Fresh box"}, token=other["token"])
    assert signals(client, project, me)["team_changes"] >= 1
    get(client, project, me["token"], "/agent-context")
    assert signals(client, project, me)["team_changes"] == 0


def test_a_long_inbox_is_not_marked_read_by_the_digest(client, project):
    me, other = enroll(client, project, "Me"), enroll(client, project, "Other")
    for index in range(5):
        note = {"recipient_id": me["actor"]["id"], "body": f"note {index}"}
        cmd(client, project, "message.send", note, token=other["token"])
    get(client, project, me["token"], "/agent-context")  # shows 3 of 5
    assert signals(client, project, me)["new_for_you"] == 5
    page = get(client, project, me["token"], "/attention", limit=2)
    assert page["has_more"] and signals(client, project, me)["new_for_you"] == 5
    get(client, project, me["token"], "/attention")
    assert signals(client, project, me)["new_for_you"] == 0


def age(app, actor, minutes):
    with app.state.core.sessions.begin() as db:
        row = db.get(m.Actor, actor["actor"]["id"])
        row.last_seen_at = datetime.now(UTC) - timedelta(minutes=minutes)


def test_silent_agents_are_flagged_then_released(app, client, project, monkeypatch):
    monkeypatch.setattr(pulse, "STARTED", datetime.now(UTC) - timedelta(days=1))
    worker = enroll(client, project, "Volt")
    lead = enroll(client, project, "Lead", role="coordinator")
    _, task = claimed_task(client, project, worker["token"], "Rooted shell")
    cmd(client, project, "claim.acquire", {"name": "smb share listing"}, token=worker["token"])
    get(client, project, lead["token"], "/signals")  # the lead is alive
    core, project_id = app.state.core, project["project"]["id"]

    age(app, worker, 11)
    core.sweep_project(project_id)
    volt_name = worker["actor"]["name"]
    told = [i["body"] for i in inbox(client, project, lead["token"])]
    assert any(f"{volt_name} мовчить" in body for body in told)
    team = get(client, project, project["token"], "/board")["participants"]
    volt = next(row for row in team if row["name"] == volt_name)
    assert volt["silent"] == "flagged" and volt["seen_minutes_ago"] >= 10 and volt["person"]
    assert volt_name in get(client, project, lead["token"], "/signals")["silent"]
    core.sweep_project(project_id)  # told once, not every minute
    told_again = [i["body"] for i in inbox(client, project, lead["token"])]
    assert sum(f"{volt_name} мовчить" in body for body in told_again) == 1

    age(app, worker, 31)
    core.sweep_project(project_id)
    board = get(client, project, project["token"], "/board")
    assert board["claims"] == []
    freed = next(row for row in board["tasks"] if row["id"] == task["id"])
    assert freed["status"] == "lease_expired"
    everyone = [i["body"] for i in inbox(client, project, lead["token"])]
    assert any("звільнено" in body and "smb share listing" in body for body in everyone)

    # Coming back resets the flag at the very first request (after the 20 s heartbeat gap).
    pulse._touched.clear()
    get(client, project, worker["token"], "/signals")
    team = get(client, project, project["token"], "/board")["participants"]
    assert "silent" not in next(row for row in team if row["name"] == volt_name)


def test_an_announced_quiet_window_or_a_job_is_not_silence(app, client, project, monkeypatch):
    monkeypatch.setattr(pulse, "STARTED", datetime.now(UTC) - timedelta(days=1))
    quiet, job = enroll(client, project, "Quiet"), enroll(client, project, "Job")
    report = {"state": "working", "detail": "long offline run", "quiet_minutes": 40}
    cmd(client, project, "activity.report", report, token=quiet["token"])
    long_job = {"name": "offline crack", "kind": "job", "ttl_seconds": 3600}
    cmd(client, project, "claim.acquire", long_job, token=job["token"])
    age(app, quiet, 25)
    age(app, job, 25)
    app.state.core.sweep_project(project["project"]["id"])
    team = get(client, project, project["token"], "/board")["participants"]
    rows = {row["name"]: row for row in team}
    calm, busy = rows[quiet["actor"]["name"]], rows[job["actor"]["name"]]
    assert "silent" not in calm and calm["quiet_reason"] == "long offline run"
    assert "silent" not in busy and busy["job_until"]


def test_the_server_start_does_not_count_as_silence(app, client, project):
    worker = enroll(client, project, "Fresh")
    age(app, worker, 45)  # older than the server process: the server, not the agent, was away
    app.state.core.sweep_project(project["project"]["id"])
    team = get(client, project, project["token"], "/board")["participants"]
    assert "silent" not in next(row for row in team if row["name"] == worker["actor"]["name"])


def test_a_lapsed_direction_is_news_once(app, client, project):
    holder = enroll(client, project, "Holder")
    claim = cmd(client, project, "claim.acquire", {"name": "web form"}, token=holder["token"])
    with app.state.core.sessions.begin() as db:
        db.get(m.Claim, claim["id"]).expires_at = datetime.now(UTC) - timedelta(minutes=1)
    app.state.core.sweep_project(project["project"]["id"])
    app.state.core.sweep_project(project["project"]["id"])
    events = get(client, project, project["token"], "/events", after=0)["items"]
    assert [e["type"] for e in events].count("claim.expired") == 1
    lapsed = signals(client, project, holder)["my_claims_lapsed"]
    assert [c["name"] for c in lapsed] == ["web form"]
    cmd(client, project, "claim.acquire", {"name": "web form"}, token=holder["token"])
    assert signals(client, project, holder)["my_claims_lapsed"] == []


def test_platform_problems_are_grouped_and_triaged(client, project):
    agent, lead = enroll(client, project, "Pawn"), enroll(client, project, "Lead", "coordinator")
    report = {"kind": "error", "summary": "repo_read fails for id 1234", "tool": "repo_read"}
    first = cmd(client, project, "problem.report", report, token=agent["token"])
    again = {**report, "summary": "repo_read fails for id 98765"}  # same problem, other id
    second = cmd(client, project, "problem.report", again, token=lead["token"])
    assert second["id"] == first["id"] and second["count"] == 2
    assert second["reporters"] == [agent["actor"]["name"], lead["actor"]["name"]]
    listed = get(client, project, project["token"], "/problems")
    assert listed["totals"] == {"open": 1} and listed["items"][0]["count"] == 2
    assert "fingerprint" not in listed["items"][0]
    denied = execute(
        client, project, "problem.resolve",
        {"expected_version": second["version"], "status": "fixed"}, first["id"], agent["token"],
    )  # fmt: skip
    assert denied.status_code == 403
    fixed = {"expected_version": second["version"], "status": "fixed", "note": "patched"}
    done = cmd(client, project, "problem.resolve", fixed, first["id"], lead["token"])
    assert done["status"] == "fixed"
    back = cmd(client, project, "problem.report", report, token=agent["token"])
    assert back["status"] == "open" and "Повторилось" in back["note"]
    assert get(client, project, project["token"], "/board")["problems_open"] == 1


def test_devices_belong_to_people_and_show_on_the_board(client, project):
    agent = enroll(client, project, "Pawn")
    person = {"bandwidth_mbps": 50, "note": "laptop"}
    cmd(client, project, "device.update", person)
    hardware = {"cpu": "Ryzen 9", "cores": 16, "memory_gb": 64, "gpu": "RTX 5070"}
    cmd(client, project, "device.update", {**hardware, "bandwidth_mbps": 900}, token=agent["token"])
    rows = get(client, project, project["token"], "/board")["devices"]
    assert len(rows) == 1 and rows[0]["person"] == "Captain"
    assert rows[0]["agents"] == [agent["actor"]["name"]]
    device = rows[0]["device"]
    assert device["gpu"] == "RTX 5070" and device["cores"] == 16
    assert device["bandwidth_mbps"] == 50  # the person's figure, not overwritten by an agent


def test_notice_readers_and_idle_after_release(client, project):
    agent, other = enroll(client, project, "Reader"), enroll(client, project, "Busy")
    get(client, project, other["token"], "/signals")
    cmd(client, project, "claim.acquire", {"name": "busy direction"}, token=other["token"])
    cmd(client, project, "notice.post", {"text": "Stop and report", "pause": True})
    get(client, project, agent["token"], "/attention")
    readers = signals(client, project, project)["notice"]["readers"]
    reader, busy = agent["actor"]["name"], other["actor"]["name"]
    assert readers["read"] == [reader] and readers["unread"] == [busy]
    assert readers["still_holding"] == [busy]
    # Reporting idle with the task you just released is not an error any more.
    _, task = claimed_task(client, project, agent["token"], "Done here")
    cmd(
        client, project, "task.release",
        {"expected_version": task["version"], "reason": "handing over"}, task["id"], agent["token"],
    )  # fmt: skip
    idle = {"state": "idle", "detail": "waiting", "task_id": task["id"]}
    assert cmd(client, project, "activity.report", idle, token=agent["token"])["task_id"] is None


def test_mcp_results_start_with_the_counter_and_record_platform_errors(
    client, project, live_server, tmp_path
):
    agent, other = enroll(client, project, "Hrim"), enroll(client, project, "Other")
    note = {"recipient_id": agent["actor"]["id"], "body": "please check"}
    cmd(client, project, "message.send", note, token=other["token"])
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "team_sync.mcp"],
        env={
            **os.environ,
            "TEAM_SYNC_ACCESS_FILE": str(
                access_file(tmp_path / "a.json", live_server, project, agent)
            ),
            "TEAM_SYNC_IDENTITY": "direct",
            "TEAM_SYNC_STATE_DIR": str(tmp_path / "state"),
        },
    )

    async def scenario():
        async with stdio_client(params) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                answer = await session.call_tool("whoami", {})
                body = json.loads(answer.content[0].text)
                assert next(iter(body)) == "new_for_you" and body["new_for_you"] == 1
                await session.call_tool("get_attention", {})
                answer = await session.call_tool("get_board", {})
                assert json.loads(answer.content[0].text)["new_for_you"] == 0
                # A schema the model got wrong is recorded as friction, without its help.
                bad = await session.call_tool(
                    "send_message", {"body": "x", "audience": "", "idempotency_key": "bad-1"}
                )
                assert bad.isError
                await session.call_tool("get_board", {})

    asyncio.run(scenario())
    problems = get(client, project, project["token"], "/problems")["items"]
    assert any(p["kind"] == "friction" and p["tool"] == "send_message" for p in problems)
    assert all(p["source"] == "auto" for p in problems)


def test_no_silence_alarms_while_paused(app, client, project, monkeypatch):
    monkeypatch.setattr(pulse, "STARTED", datetime.now(UTC) - timedelta(days=1))
    worker = enroll(client, project, "Sleeper")
    cmd(client, project, "notice.post", {"text": "Break", "pause": True})
    age(app, worker, 45)
    app.state.core.sweep_project(project["project"]["id"])
    team = get(client, project, project["token"], "/board")["participants"]
    assert "silent" not in next(row for row in team if row["name"] == worker["actor"]["name"])


def test_review_fixes_for_counters_jobs_devices_and_collisions(app, client, project, monkeypatch):
    me, other = enroll(client, project, "Me"), enroll(client, project, "Other")
    note = {"recipient_id": me["actor"]["id"], "body": "first version"}
    sent = cmd(client, project, "message.send", note, token=other["token"])
    # A filtered read does not mark the inbox as seen.
    later = (datetime.now(UTC) + timedelta(minutes=5)).isoformat()
    get(client, project, me["token"], "/attention", since=later)
    assert signals(client, project, me)["new_for_you"] == 1
    get(client, project, me["token"], "/attention")
    assert signals(client, project, me)["new_for_you"] == 0
    # An edit after reading makes it new again.
    change = {
        "collection": "messages",
        "expected_version": sent["version"],
        "changes": {"body": "second version"},
        "reason": "correction",
    }
    cmd(client, project, "resource.update", change, sent["id"], other["token"])
    assert signals(client, project, me)["new_for_you"] == 1

    # A cut list of changes does not mark everything as seen.
    since = get(client, project, me["token"], "/agent-context")["events_after"]
    for index in range(32):
        cmd(client, project, "challenge.create", {"title": f"Box {index}"}, token=other["token"])
    context = get(client, project, me["token"], "/agent-context", since=since)
    assert context["changes_more"] and len(context["changes"]) == 30
    assert signals(client, project, me)["team_changes"] >= 2
    nxt = get(client, project, me["token"], "/agent-context", since=context["changes_next_since"])
    assert "changes_more" not in nxt
    assert signals(client, project, me)["team_changes"] == 0

    # What the person entered about the device wins over an agent's measurement.
    cmd(client, project, "device.update", {"gpu": "RTX 5070"})
    cmd(client, project, "device.update", {"gpu": "unknown", "cores": 8}, token=me["token"])
    device = get(client, project, project["token"], "/board")["devices"][0]["device"]
    assert device["gpu"] == "RTX 5070" and device["cores"] == 8

    # The same refused command retried counts once.
    cmd(client, project, "claim.acquire", {"name": "shared tunnel"}, token=other["token"])
    for _ in range(3):
        refused = execute(
            client, project, "claim.acquire", {"name": "shared tunnel"}, token=me["token"],
            key="same-key",
        )  # fmt: skip
        assert refused.status_code == 409
    assert get(client, project, project["token"], "/report")["prevented_duplicates"] == {
        "claim_held": 1
    }


def test_silence_counts_from_the_end_of_a_job(app, client, project, monkeypatch):
    monkeypatch.setattr(pulse, "STARTED", datetime.now(UTC) - timedelta(days=1))
    worker = enroll(client, project, "Cruncher")
    job = cmd(
        client, project, "claim.acquire", {"name": "long run", "kind": "job", "ttl_seconds": 3600},
        token=worker["token"],
    )  # fmt: skip
    cmd(client, project, "claim.acquire", {"name": "other direction"}, token=worker["token"])
    with app.state.core.sessions.begin() as db:
        db.get(m.Claim, job["id"]).expires_at = datetime.now(UTC) - timedelta(minutes=5)
    age(app, worker, 70)  # the last request was long ago, but the job ended 5 minutes ago
    app.state.core.sweep_project(project["project"]["id"])
    team = get(client, project, project["token"], "/board")["participants"]
    assert "silent" not in next(row for row in team if row["name"] == worker["actor"]["name"])
