"""Pinned notice and pause, inbox order, group addressing, claim overlap and signals."""

import asyncio
import json
import os
import sys
import threading
import time

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from .conftest import enroll, execute, headers
from .test_review import claimed_task, inbox, ok, root


def cmd(client, project, operation, arguments, resource_id=None, token=None):
    return ok(execute(client, project, operation, arguments, resource_id, token))


def get(client, project, token, path, **params):
    return ok(client.get(root(project) + path, headers=headers(token), params=params))


def test_a_person_can_pause_everyone_and_resume(client, project):
    agent = enroll(client, project, "Pawn")
    denied = execute(client, project, "notice.post", {"text": "stop"}, token=agent["token"])
    assert denied.status_code == 403
    stop = {"text": "Stop and write a report", "pause": True}
    cmd(client, project, "notice.post", stop)
    state = get(client, project, agent["token"], "/agent-context")["project_state"]
    assert state["paused"] is True and state["work_state"] == "paused"
    assert (
        state["notice"]["text"] == "Stop and write a report" and state["notice"]["by"] == "Captain"
    )
    assert "атомарний крок" in state["pause_instruction"]
    seen = get(client, project, agent["token"], "/signals")
    assert seen["paused"] is True and seen["notice"]["pause"] is True
    assert seen["urgent"] >= 1 and seen["from_humans"] >= 1  # also arrived as a message
    first = get(client, project, agent["token"], "/attention")["items"][0]
    assert first["body"].startswith("ПАУЗА") and first["priority"] == "urgent"
    ok(execute(client, project, "notice.clear", {}))
    state = get(client, project, agent["token"], "/agent-context")["project_state"]
    assert "paused" not in state and "notice" not in state
    again = get(client, project, agent["token"], "/signals")
    assert again["paused"] is False and again["notice"] is None
    # The resume reaches the inbox as the latest word (it supersedes the pause message).
    latest = get(client, project, agent["token"], "/attention")["items"][0]
    assert latest["body"].startswith("Пауза знята")


def test_inbox_shows_people_first_then_urgent_then_newest(client, project):
    me, other = enroll(client, project, "Me"), enroll(client, project, "Other")
    for index in range(3):
        note = {"recipient_id": me["actor"]["id"], "body": f"old note {index}"}
        cmd(client, project, "message.send", note, token=other["token"])
    urgent = {
        "recipient_id": me["actor"]["id"],
        "body": "urgent from an agent",
        "priority": "urgent",
    }
    cmd(client, project, "message.send", urgent, token=other["token"])
    ok(
        execute(
            client,
            project,
            "message.send",
            {"recipient_id": me["actor"]["id"], "body": "from a person"},
        )
    )
    page = get(client, project, me["token"], "/attention")
    bodies = [item["body"] for item in page["items"]]
    assert bodies[0] == "from a person" and bodies[1] == "urgent from an agent"
    assert bodies[2:] == ["old note 2", "old note 1", "old note 0"]  # newest first
    assert page["urgent_total"] == 1 and page["from_humans_total"] == 1
    cutoff = page["items"][2]["created_at"]
    newer = get(client, project, me["token"], "/attention", since=cutoff)
    assert [i["body"] for i in newer["items"]] == ["from a person", "urgent from an agent"]


def test_messages_can_be_addressed_to_a_group(client, project):
    worker, helper, lead, outsider = (
        enroll(client, project, "Worker"),
        enroll(client, project, "Helper"),
        enroll(client, project, "Lead", role="coordinator"),
        enroll(client, project, "Outsider"),
    )
    _, task = claimed_task(client, project, worker["token"], "Takeoff")
    ok(execute(client, project, "task.join", {"note": "help"}, task["id"], helper["token"]))
    plan = {"body": "Switch to plan B", "audience": f"task:{task['id']}"}
    sent = cmd(client, project, "message.send", plan, token=lead["token"])
    assert sent["sent"] == 2 and "Takeoff" in sent["audience"]
    for who, expected in ((worker, 1), (helper, 1), (outsider, 0), (lead, 0)):
        bodies = [i["body"] for i in inbox(client, project, who["token"])]
        assert bodies.count("Switch to plan B") == expected
    held = ok(
        execute(
            client,
            project,
            "claim.acquire",
            {"name": "shared tunnel", "kind": "job"},
            token=worker["token"],
        )
    )
    free = {"body": "Please free it", "audience": "claim:tunnel"}
    to_holder = cmd(client, project, "message.send", free, token=lead["token"])
    assert to_holder["sent"] == 1 and held["holder_id"] == worker["actor"]["id"]
    decide = {"body": "Need a decision", "audience": "role:coordinator"}
    to_lead = cmd(client, project, "message.send", decide, token=worker["token"])
    assert to_lead["sent"] == 2  # the coordinator and the owner
    missing = {"body": "x", "audience": "claim:nothing-here"}
    nobody = execute(client, project, "message.send", missing, token=worker["token"])
    assert nobody.status_code == 404 and nobody.json()["code"] == "no_recipients"
    bad = execute(
        client,
        project,
        "message.send",
        {"body": "x", "audience": "everyone"},
        token=worker["token"],
    )
    assert bad.status_code == 422 and bad.json()["code"] == "bad_audience"
    both = execute(
        client, project, "message.send",
        {"body": "x", "audience": "role:agents", "recipient_id": lead["actor"]["id"]},
        token=worker["token"],
    )  # fmt: skip
    assert both.status_code == 422


def test_claims_on_the_same_resource_or_a_similar_name_collide(client, project):
    volt, bars = enroll(client, project, "Volt"), enroll(client, project, "Bars")
    job = {"name": "offline run alpha", "resource": "hash-7f3a", "kind": "job"}
    first = cmd(client, project, "claim.acquire", job, token=volt["token"])
    rival = {"name": "different words entirely", "resource": "Hash 7F3A"}
    clash = execute(client, project, "claim.acquire", rival, token=bars["token"])
    assert clash.status_code == 409 and clash.json()["code"] == "claim_overlap"
    assert (
        clash.json()["holder"] == volt["actor"]["name"]
        and "same resource" in clash.json()["detail"]
    )
    similar = execute(
        client, project, "claim.acquire", {"name": "offline run alpha two"}, token=bars["token"]
    )
    assert similar.status_code == 409 and similar.json()["code"] == "claim_overlap"
    forced = execute(
        client, project, "claim.acquire", {"name": "offline run alpha two", "allow_overlap": True},
        token=bars["token"],
    )  # fmt: skip
    assert forced.status_code == 200
    unrelated = execute(
        client, project, "claim.acquire", {"name": "web form review"}, token=bars["token"]
    )
    assert unrelated.status_code == 200
    board = get(client, project, project["token"], "/board")["claims"]
    assert {c["kind"] for c in board} == {"job", "direction"}
    # Stopping someone else's job tells its owner.
    stop = {"expected_version": first["version"], "note": "CPU needed"}
    cmd(client, project, "claim.release", stop, first["id"], project["token"])
    told = [
        i for i in inbox(client, project, volt["token"]) if "released your direction" in i["body"]
    ]
    assert told and told[0]["priority"] == "urgent"


def access_file(path, live_server, project, agent):
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "url": live_server,
                "project_id": project["project"]["id"],
                "token": agent["token"],
                "actor_id": agent["actor"]["id"],
                "name": agent["actor"]["name"],
            }
        )
    )
    return path


def mcp_params(tmp_path, live_server, project, agent):
    return StdioServerParameters(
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


def test_every_tool_result_carries_signals_and_await_work_sees_pause(
    client, project, live_server, tmp_path
):
    agent = enroll(client, project, "Hrim")
    ok(execute(client, project, "notice.post", {"text": "Report in 10 minutes", "pause": False}))
    params = mcp_params(tmp_path, live_server, project, agent)

    def pause_later():
        time.sleep(4)
        httpx.post(
            f"{live_server}{root(project)}/commands",
            headers=headers(project["token"]),
            json={
                "operation": "notice.post",
                "arguments": {"text": "Stop now", "pause": True},
                "idempotency_key": "pause-1",
            },
        )

    def clear_later():
        time.sleep(4)
        httpx.post(
            f"{live_server}{root(project)}/commands",
            headers=headers(project["token"]),
            json={"operation": "notice.clear", "arguments": {}, "idempotency_key": "clear-1"},
        )

    async def call(session, name, **arguments):
        answer = await session.call_tool(name, arguments)
        assert not answer.isError, answer.content
        return json.loads(answer.content[0].text)

    async def scenario():
        async with stdio_client(params) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                context = await call(session, "get_context")
                signals = context["signals"]  # without any extra call by the model
                assert (
                    signals["notice"]["text"] == "Report in 10 minutes"
                    and signals["from_humans"] >= 1
                )
                assert "get_attention" in signals["next"]
                again = await call(session, "get_context")
                assert "signals" not in again  # told once, then quiet (and rate limited)
                thread = threading.Thread(target=pause_later)
                thread.start()
                woke = await call(session, "await_work", role="worker", max_minutes=1)
                thread.join()
                assert woke["reason"] in {"paused", "messages", "notice"}
                if woke["reason"] != "paused":
                    woke = await call(
                        session,
                        "await_work",
                        role="worker",
                        max_minutes=1,
                        after=woke["events_after"],
                    )
                assert woke["reason"] == "paused" and "атомарний крок" in woke["instruction"]
                thread = threading.Thread(target=clear_later)
                thread.start()
                seen = []
                cursor = woke["events_after"]
                for _ in range(4):  # pending messages are delivered first, then the resume
                    step = await call(
                        session, "await_work", role="worker", max_minutes=1, after=cursor
                    )
                    seen.append(step["reason"])
                    cursor = step["events_after"]
                    if step["reason"] == "resumed":
                        break
                thread.join()
                assert seen[-1] == "resumed", seen

    asyncio.run(scenario())


def test_review_findings_regressions(client, project):
    agent = enroll(client, project, "Pawn")
    # An empty audience is refused instead of becoming a broadcast.
    empty = execute(
        client, project, "message.send", {"body": "x", "audience": ""}, token=agent["token"]
    )
    assert empty.status_code == 422
    # Re-taking your own claim records the resource and kind it now has.
    first = cmd(client, project, "claim.acquire", {"name": "shared box"}, token=agent["token"])
    again = cmd(
        client, project, "claim.acquire",
        {"name": "shared box", "resource": "Box 7", "kind": "job"}, token=agent["token"],
    )  # fmt: skip
    assert again["id"] == first["id"] and again["resource"] == "box 7" and again["kind"] == "job"
    # A pause and its resume are one thread: only the newest word stays pending.
    cmd(client, project, "notice.post", {"text": "Hold on", "pause": True})
    cmd(client, project, "notice.clear", {})
    bodies = [i["body"] for i in get(client, project, agent["token"], "/attention")["items"]]
    assert any(b.startswith("Пауза знята") for b in bodies)
    assert not any(b.startswith("ПАУЗА") for b in bodies)
    # A tiny context budget never drops the pause or the person's words.
    cmd(client, project, "notice.post", {"text": "Stop and hand over", "pause": True})
    small = get(client, project, agent["token"], "/agent-context", max_chars=4000)
    state = small["project_state"]
    assert state["paused"] is True and state["notice"]["text"] == "Stop and hand over"


def test_group_and_overlap_edges(client, project):
    worker = enroll(client, project, "Worker")
    # role:coordinator reaches the owner, who leads the project.
    lead = {"body": "Need a decision", "audience": "role:coordinator"}
    sent = cmd(client, project, "message.send", lead, token=worker["token"])
    assert sent["sent"] == 1
    # A one-letter fragment does not match every direction.
    cmd(client, project, "claim.acquire", {"name": "alpha box"}, token=worker["token"])
    short = {"body": "x", "audience": "claim:a"}
    assert execute(client, project, "message.send", short).status_code == 404
    # Half the words in common is not "the same direction".
    other = enroll(client, project, "Other")
    cmd(client, project, "claim.acquire", {"name": "nmap scan web"}, token=worker["token"])
    cmd(client, project, "claim.acquire", {"name": "nmap scan smb"}, token=other["token"])
