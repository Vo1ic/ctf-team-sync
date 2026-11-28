"""await_work: one blocking call instead of a model turn every few seconds."""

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


def test_await_work_wakes_on_a_question_once_and_otherwise_times_out(
    client, project, live_server, tmp_path
):
    expert = enroll(client, project, "Expert")
    pawn = enroll(client, project, "Pawn")
    challenge = execute(client, project, "challenge.create", {"title": "C"}).json()
    task = execute(
        client, project, "task.create", {"title": "T", "challenge_id": challenge["id"]}
    ).json()
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "team_sync.mcp"],
        env={
            **os.environ,
            "TEAM_SYNC_ACCESS_FILE": str(
                access_file(tmp_path / "e.json", live_server, project, expert)
            ),
            "TEAM_SYNC_IDENTITY": "direct",
            "TEAM_SYNC_STATE_DIR": str(tmp_path / "state"),
        },
    )

    def ask_later():
        time.sleep(4)
        response = httpx.post(
            f"{live_server}/api/v1/projects/{project['project']['id']}/commands",
            headers=headers(pawn["token"]),
            json={
                "operation": "question.ask",
                "arguments": {"question": "How do bit planes hide data?", "task_id": task["id"]},
                "idempotency_key": "ask-1",
            },
        )
        assert response.status_code == 200, response.text

    async def call(session, **arguments):
        started = time.monotonic()
        answer = await session.call_tool("await_work", arguments)
        assert not answer.isError, answer.content
        return json.loads(answer.content[0].text), time.monotonic() - started

    async def scenario():
        async with stdio_client(params) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                thread = threading.Thread(target=ask_later)
                thread.start()
                woke, waited = await call(session, role="expert", max_minutes=1)
                thread.join()
                assert woke["reason"] == "questions" and waited < 30
                assert woke["questions"][0]["title"].startswith("How do bit planes")
                # The same open question is not reported again (no wake-up loop)...
                again, _ = await call(
                    session, role="expert", max_minutes=0.1, after=woke["events_after"]
                )
                assert again["reason"] == "timeout"
                # ...and a worker is not woken by questions meant for experts.
                other, _ = await call(session, role="worker", max_minutes=0.1)
                assert other["reason"] in {"timeout", "messages"}

    asyncio.run(scenario())


def test_await_work_returns_stop_immediately_when_everything_is_solved(
    client, project, live_server, tmp_path
):
    agent = enroll(client, project, "Hrim")
    challenge = execute(client, project, "challenge.create", {"title": "C"}).json()
    task = execute(
        client, project, "task.create", {"title": "T", "challenge_id": challenge["id"]}
    ).json()
    claimed = execute(
        client, project, "task.claim", {"expected_version": 1}, task["id"], agent["token"]
    )
    flag = execute(
        client,
        project,
        "flag.create",
        {"value": "CTF{x}", "task_id": task["id"]},
        token=agent["token"],
    ).json()
    execute(
        client, project, "flag.verify", {"expected_version": 1, "status": "confirmed"}, flag["id"]
    )
    assert claimed.status_code == 200
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "team_sync.mcp"],
        env={
            **os.environ,
            "TEAM_SYNC_ACCESS_FILE": str(
                access_file(tmp_path / "h.json", live_server, project, agent)
            ),
            "TEAM_SYNC_IDENTITY": "direct",
            "TEAM_SYNC_STATE_DIR": str(tmp_path / "state"),
        },
    )

    async def scenario():
        async with stdio_client(params) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                started = time.monotonic()
                answer = await session.call_tool("await_work", {"max_minutes": 5})
                woke = json.loads(answer.content[0].text)
                assert woke["reason"] == "stop" and time.monotonic() - started < 15
                assert woke["project_state"]["stop"] is True
                # Reported once: after the pending messages are delivered, asking again waits
                # instead of spinning on the same "stop" answer.
                reasons = []
                for _ in range(3):
                    step = json.loads(
                        (await session.call_tool("await_work", {"max_minutes": 0.1}))
                        .content[0]
                        .text
                    )
                    reasons.append(step["reason"])
                    if step["reason"] == "timeout":
                        break
                assert reasons[-1] == "timeout" and "stop" not in reasons, reasons

    asyncio.run(scenario())
