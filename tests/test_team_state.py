"""Shared awareness and the stop signal: names, activity, changes, project_state."""

from .conftest import enroll, execute, headers
from .test_review import claimed_task, inbox, ok, root


def context(client, project, token, **params):
    return ok(client.get(root(project) + "/agent-context", headers=headers(token), params=params))


def test_context_shows_who_does_what_and_what_changed(client, project):
    hrim, iskra = enroll(client, project, "Hrim"), enroll(client, project, "Iskra")
    _, task = claimed_task(client, project, hrim["token"], "Takeoff")
    before = context(client, project, iskra["token"])
    team_task = before["sections"]["team_tasks"]["items"][0]
    assert team_task["assignee_name"] == hrim["actor"]["name"]  # a name, not only a UUID
    assert before["project_state"]["work_state"] == "active" and not before["project_state"]["stop"]
    ok(
        execute(
            client,
            project,
            "activity.report",
            {"state": "working", "detail": "Full nmap of the target", "task_id": task["id"]},
            token=hrim["token"],
        )
    )
    ok(
        execute(
            client,
            project,
            "finding.create",
            {
                "title": "Open ports",
                "body": "22, 80",
                "evidence": "nmap -p-",
                "task_id": task["id"],
            },
            token=hrim["token"],
        )
    )
    after = context(client, project, iskra["token"], since=before["events_after"])
    row = next(t for t in after["team"] if t["name"] == hrim["actor"]["name"])
    assert row["state"] == "working" and "Full nmap" in row["detail"]
    assert all(t["name"] != iskra["actor"]["name"] for t in after["team"])  # never yourself
    kinds = {(c["type"], c["by"]) for c in after["changes"]}
    assert ("finding.create", hrim["actor"]["name"]) in kinds
    assert all(c["by"] != iskra["actor"]["name"] for c in after["changes"])
    finding = after["sections"]["recent_findings"]["items"][0]
    assert finding["author_name"] == hrim["actor"]["name"]
    assert "changes" not in context(client, project, iskra["token"])  # only on request


def test_a_joined_helper_can_report_activity(client, project):
    hrim, iskra = enroll(client, project, "Hrim"), enroll(client, project, "Iskra")
    _, task = claimed_task(client, project, hrim["token"], "Takeoff")
    report = {"state": "working", "detail": "recon", "task_id": task["id"]}
    denied = execute(client, project, "activity.report", report, token=iskra["token"])
    assert denied.status_code == 403
    ok(execute(client, project, "task.join", {"note": "recon help"}, task["id"], iskra["token"]))
    ok(execute(client, project, "activity.report", report, token=iskra["token"]))


def test_everyone_is_told_to_stop_when_the_last_flag_is_confirmed(client, project):
    hrim, iskra, idle = (enroll(client, project, n) for n in ("Hrim", "Iskra", "Idle"))
    _, task = claimed_task(client, project, hrim["token"], "Takeoff")
    ok(execute(client, project, "task.join", {"note": "help"}, task["id"], iskra["token"]))
    flag = ok(
        execute(
            client,
            project,
            "flag.create",
            {"value": "CTF{root}", "task_id": task["id"]},
            token=hrim["token"],
        )
    )
    assert context(client, project, idle["token"])["project_state"]["stop"] is False
    ok(
        execute(
            client,
            project,
            "flag.verify",
            {"expected_version": 1, "status": "confirmed"},
            flag["id"],
        )
    )
    state = context(client, project, idle["token"])["project_state"]
    assert state["stop"] is True and state["work_state"] == "solved"
    assert "зупиніться" in state["instruction"]
    for who in (iskra, idle):  # a joined helper and an idle agent, not only the holder
        assert any("розв'язано" in item["body"] for item in inbox(client, project, who["token"]))
    assert any("підтверджено" in item["body"] for item in inbox(client, project, hrim["token"]))
    again = ok(
        execute(
            client,
            project,
            "flag.create",
            {"value": "CTF{b}", "task_id": task["id"]},
            token=hrim["token"],
        )
    )
    state = context(client, project, idle["token"])["project_state"]
    assert state["stop"] is False  # a new candidate is waiting: not finished yet
    assert again["verification_status"] == "unverified"
    stops = [i for i in inbox(client, project, idle["token"]) if "розв'язано" in i["body"]]
    assert len(stops) == 1  # announced once


def test_team_shows_last_action_even_without_activity_reports(client, project):
    hrim, iskra = enroll(client, project, "Hrim"), enroll(client, project, "Iskra")
    _, task = claimed_task(client, project, hrim["token"], "Takeoff")
    seen = context(client, project, iskra["token"])
    row = next(t for t in seen["team"] if t["name"] == hrim["actor"]["name"])
    assert row["last_action"] == "task.claim" and row["last_action_at"]
    assert seen["team"][0]["name"] == hrim["actor"]["name"]  # newest action first
    small = context(client, project, iskra["token"], max_chars=4000, limit=1)
    assert "truncated_sections" in small or not small["truncated"]


def test_a_full_review_is_due_every_half_hour_and_resets_with_a_log(client, project):
    from sqlalchemy import text

    hrim = enroll(client, project, "Hrim")
    assert context(client, project, hrim["token"])["project_state"]["review_due"] is False  # empty
    claimed_task(client, project, hrim["token"], "Takeoff")
    state = context(client, project, hrim["token"])["project_state"]
    assert state["review_due"] is True and state["last_review_at"] is None
    ok(execute(client, project, "log.create", {"body": "REVIEW: all quiet", "level": "info"}))
    state = context(client, project, hrim["token"])["project_state"]
    assert state["review_due"] is False and state["last_review_at"]
    board = ok(client.get(root(project) + "/board", headers=headers(project["token"])))
    assert board["project_state"]["review_due"] is False
    engine = client.app.state.core.engine
    with engine.begin() as connection:
        connection.execute(text("update logs set created_at = created_at - interval '31 minutes'"))
    assert context(client, project, hrim["token"])["project_state"]["review_due"] is True


def test_a_compact_context_keeps_a_gist_of_each_message(client, project):
    hrim, iskra = enroll(client, project, "Hrim"), enroll(client, project, "Iskra")
    for index in range(4):
        body = f"Message {index} with a body long enough to be dropped at a tiny budget. " * 4
        ok(
            execute(
                client, project, "message.send",
                {"recipient_id": iskra["actor"]["id"], "body": body}, token=hrim["token"],
            )
        )  # fmt: skip
    small = ok(
        client.get(
            root(project) + "/agent-context",
            headers=headers(iskra["token"]),
            params={"max_chars": 4000, "limit": 4},
        )
    )
    items = small["sections"]["messages"]["items"]
    assert items and all(item.get("gist") or item.get("body") for item in items)
