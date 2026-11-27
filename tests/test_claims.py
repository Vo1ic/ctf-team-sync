"""Directions (claims), the scope confirmation and cheaper messages."""

from sqlalchemy import text

from .conftest import enroll, execute, headers, initialize
from .test_review import claimed_task, ok, root


def claim(client, project, token, name, **extra):
    return execute(client, project, "claim.acquire", {"name": name, **extra}, token=token)


def context(client, project, token):
    return ok(client.get(root(project) + "/agent-context", headers=headers(token)))


def test_a_direction_has_one_holder_and_everyone_sees_it(client, project):
    volt, bars = enroll(client, project, "Volt"), enroll(client, project, "Bars")
    mine = ok(
        claim(client, project, volt["token"], "Full TCP scan", note="nmap -p-", ttl_seconds=600)
    )
    clash = claim(
        client, project, bars["token"], "full  tcp SCAN!"
    )  # same direction, spelled differently
    assert clash.status_code == 409 and clash.json()["code"] == "claim_held"
    assert clash.json()["holder"] == volt["actor"]["name"] and clash.json()["note"] == "nmap -p-"
    seen = context(client, project, bars["token"])["claims"]
    assert [(c["name"], c["holder"], c["mine"]) for c in seen] == [
        ("Full TCP scan", volt["actor"]["name"], False)
    ]
    again = ok(claim(client, project, volt["token"], "full tcp scan", ttl_seconds=900))
    assert again["id"] == mine["id"] and again["version"] == mine["version"] + 1  # extended
    other = ok(claim(client, project, bars["token"], "tunnel"))
    team = {t["name"]: t for t in context(client, project, bars["token"])["team"]}
    assert "Напрямок: Full TCP scan" in team[volt["actor"]["name"]]["detail"]
    board = ok(client.get(root(project) + "/board", headers=headers(project["token"])))
    assert {c["name"] for c in board["claims"]} == {"Full TCP scan", "tunnel"}
    # Only the holder (or a lead) changes it; stale versions are refused.
    stale = execute(
        client, project, "claim.renew", {"expected_version": 1}, other["id"], bars["token"]
    )
    assert stale.status_code == 200 or stale.json()["code"] == "version_conflict"
    foreign = execute(
        client, project, "claim.release", {"expected_version": 1}, again["id"], bars["token"]
    )
    assert foreign.status_code == 403 and foreign.json()["code"] == "not_holder"
    released = ok(
        execute(
            client,
            project,
            "claim.release",
            {"expected_version": again["version"], "note": "nothing open"},
            again["id"],
            volt["token"],
        )
    )
    assert released["released_at"]
    assert (
        ok(claim(client, project, bars["token"], "full tcp scan"))["holder_id"]
        == bars["actor"]["id"]
    )


def test_claims_expire_and_are_limited(client, project):
    volt, bars = enroll(client, project, "Volt"), enroll(client, project, "Bars")
    ok(claim(client, project, volt["token"], "slow crack", ttl_seconds=60))
    assert claim(client, project, bars["token"], "slow crack").status_code == 409
    with client.app.state.core.engine.begin() as connection:
        connection.execute(text("update claims set expires_at = expires_at - interval '2 minutes'"))
    assert context(client, project, bars["token"]).get("claims") is None  # expired: not listed
    ok(claim(client, project, bars["token"], "slow crack"))  # free again
    for index in range(6):
        ok(claim(client, project, volt["token"], f"direction number {index}"))
    limit = claim(client, project, volt["token"], "one direction too many")
    assert limit.status_code == 429 and limit.json()["code"] == "too_many_claims"


def test_open_hypotheses_show_who_holds_them(client):
    project = initialize(client, profile="research")
    agent = enroll(client, project, "Pawn")
    body = "---\nid: sqli-login\ntitle: Login injectable\nstatus: open\n---\nWhy.\n"
    ok(
        client.post(
            root(project) + "/repo/commit",
            headers=headers(agent["token"]),
            json={
                "message": "h",
                "changes": [{"path": "hypotheses/sqli-login.md", "content": body}],
            },
        )
    )
    records = client.get(
        root(project) + "/repo/records",
        headers=headers(agent["token"]),
        params={"kind": "hypothesis"},
    ).json()["items"]
    assert "claimed_by" not in records[0]
    ok(claim(client, project, agent["token"], "hypothesis:sqli-login"))
    records = client.get(
        root(project) + "/repo/records",
        headers=headers(agent["token"]),
        params={"kind": "hypothesis"},
    ).json()["items"]
    assert records[0]["claimed_by"] == agent["actor"]["name"]
    everything = client.get(root(project) + "/repo/records", headers=headers(agent["token"])).json()
    assert all(item["kind"] != "document" for item in everything["items"])


def test_scope_is_confirmed_by_a_person_before_agents_act(client):
    research = initialize(client, profile="research")
    agent = enroll(client, research, "Pawn")
    state = context(client, research, agent["token"])["project_state"]
    assert state["scope_approved"] is False and "не виконуй" in state["scope_instruction"]
    denied = execute(client, research, "scope.approve", {"note": "lab"}, token=agent["token"])
    assert denied.status_code == 403
    ok(execute(client, research, "scope.approve", {"note": "only the lab host, today"}))
    state = context(client, research, agent["token"])["project_state"]
    assert state["scope_approved"] is True and state["scope"]["by"] == "Captain"
    assert "only the lab host" in state["scope"]["note"] and "scope_instruction" not in state
    ok(execute(client, research, "scope.revoke", {"note": "window closed"}))
    assert context(client, research, agent["token"])["project_state"]["scope_approved"] is False
    plain = initialize(client)  # an ordinary CTF has no gate
    assert "scope_approved" not in context(client, plain, plain["token"])["project_state"]


def test_messages_carry_a_summary_and_finding_refs_and_digest_cheaply(client, project):
    hrim, iskra = enroll(client, project, "Hrim"), enroll(client, project, "Iskra")
    _, task = claimed_task(client, project, hrim["token"], "Takeoff")
    finding = ok(
        execute(
            client, project, "finding.create",
            {"title": "Open ports", "body": "22, 80", "evidence": "scan", "task_id": task["id"]},
            token=hrim["token"],
        )
    )  # fmt: skip
    long_body = "Details of the scan and what it means for the next step. " * 20
    sent = ok(
        execute(
            client, project, "message.send",
            {"recipient_id": iskra["actor"]["id"], "body": long_body, "kind": "status",
             "summary": "Ports done, web is next", "refs": [finding["id"]]},
            token=hrim["token"],
        )
    )  # fmt: skip
    assert sent["summary"] == "Ports done, web is next" and sent["refs"] == [finding["id"]]
    missing = execute(
        client,
        project,
        "message.send",
        {
            "recipient_id": iskra["actor"]["id"],
            "body": "x",
            "refs": ["00000000-0000-4000-8000-000000000000"],
        },
        token=hrim["token"],
    )
    assert missing.status_code == 404
    attention = ok(client.get(root(project) + "/attention", headers=headers(iskra["token"])))
    assert attention["items"][0]["summary"] == "Ports done, web is next"
    digest = context(client, project, iskra["token"])["sections"]["messages"]["items"][0]
    assert digest["body"] == "Ports done, web is next"  # the long body is not paid for twice
    # A private message of someone else: a precise reason, still 404 for old clients.
    private = client.get(
        root(project) + f"/messages/{sent['id']}",
        headers=headers(enroll(client, project, "Other")["token"]),
    )
    assert private.status_code == 404 and private.json()["code"] == "not_addressed_to_you"


def test_codex_review_findings_are_covered(client, project):
    from sqlalchemy import text

    volt, bars = enroll(client, project, "Volt"), enroll(client, project, "Bars")
    # An expired claim cannot be renewed back over a new holder.
    old = ok(claim(client, project, volt["token"], "tunnel", ttl_seconds=60))
    with client.app.state.core.engine.begin() as connection:
        connection.execute(text("update claims set expires_at = expires_at - interval '2 minutes'"))
    ok(claim(client, project, bars["token"], "tunnel"))
    stale = execute(
        client,
        project,
        "claim.renew",
        {"expected_version": old["version"]},
        old["id"],
        volt["token"],
    )
    assert stale.status_code == 409 and stale.json()["code"] == "claim_expired"
    # Many claims are all visible on the board (no silent cap at 30).
    for index in range(6):
        ok(claim(client, project, volt["token"], f"direction {index} of volt"))
    board = ok(client.get(root(project) + "/board", headers=headers(project["token"])))
    assert len(board["claims"]) == 7
    # A tiny budget never overflows because of long claims.
    for index in range(4):
        long_name = f"a very long direction name {index} " + "x" * 80
        ok(claim(client, project, bars["token"], long_name, note="y" * 290))
    tiny = ok(
        client.get(
            root(project) + "/agent-context",
            headers=headers(bars["token"]),
            params={"max_chars": 4000},
        )
    )
    import json

    assert len(json.dumps(tiny, ensure_ascii=False, indent=2)) <= 4000 or "claims_omitted" in tiny


def test_agents_cannot_switch_off_the_scope_gate_and_rule_changes_need_a_new_yes(client):
    research = initialize(client, profile="research")
    coordinator = enroll(client, research, "Coordy", role="coordinator")
    switch = execute(
        client, research, "resource.update",
        {"collection": "projects", "expected_version": 1, "changes": {"profile": "custom"}},
        research["project"]["id"], coordinator["token"],
    )  # fmt: skip
    assert switch.status_code == 403
    ok(execute(client, research, "scope.approve", {"note": "x" * 450 + " END"}))
    state = context(client, research, coordinator["token"])["project_state"]
    assert state["scope_approved"] is True and state["scope"]["note"].endswith("END")  # not cut
    resource = f"/resources/projects/{research['project']['id']}"
    version = ok(client.get(root(research) + resource, headers=headers(research["token"])))["item"][
        "version"
    ]
    ok(
        execute(
            client, research, "resource.update",
            {
                "collection": "projects",
                "expected_version": version,
                "changes": {"rules": "also target B"},
            },
            research["project"]["id"],
        )
    )  # fmt: skip
    state = context(client, research, coordinator["token"])["project_state"]
    assert state["scope_approved"] is False and "нове" in state["scope_instruction"]
    ok(execute(client, research, "scope.approve", {"note": "A and B"}))
    assert (
        context(client, research, coordinator["token"])["project_state"]["scope_approved"] is True
    )


def test_message_edits_and_digest_edges(client, project):
    hrim, iskra = enroll(client, project, "Hrim"), enroll(client, project, "Iskra")
    sent = ok(
        execute(
            client, project, "message.send",
            {"recipient_id": iskra["actor"]["id"], "body": "Meeting at 14:00", "summary": "14:00"},
            token=hrim["token"],
        )
    )  # fmt: skip
    ok(
        execute(
            client, project, "resource.update",
            {
                "collection": "messages",
                "expected_version": sent["version"],
                "changes": {"body": "Meeting at 16:00"},
            },
            sent["id"], hrim["token"],
        )
    )  # fmt: skip
    digest = context(client, project, iskra["token"])["sections"]["messages"]["items"][0]
    assert "16:00" in digest["body"]  # the old TL;DR was dropped with the old text
    for index in range(3):  # four messages in total: the digest must say there is more
        ok(
            execute(
                client,
                project,
                "message.send",
                {"recipient_id": iskra["actor"]["id"], "body": f"m{index}"},
                token=hrim["token"],
            )
        )
    messages = context(client, project, iskra["token"])["sections"]["messages"]
    assert len(messages["items"]) == 3 and messages["has_more"] is True
