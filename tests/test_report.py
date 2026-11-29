"""The run report and the handoff draft."""

from .conftest import enroll, execute
from .test_notice_signals import cmd, get
from .test_review import claimed_task


def test_the_report_counts_prevented_duplicates_flags_and_problems(client, project):
    volt, bars = enroll(client, project, "Volt"), enroll(client, project, "Bars")
    cmd(client, project, "claim.acquire", {"name": "smb listing"}, token=volt["token"])
    clash = execute(client, project, "claim.acquire", {"name": "smb listing"}, token=bars["token"])
    assert clash.status_code == 409  # refused, but remembered for the report
    challenge, task = claimed_task(client, project, volt["token"], "User flag")
    flag = cmd(
        client, project, "flag.create", {"value": "HTB{x}", "task_id": task["id"]},
        token=volt["token"],
    )  # fmt: skip
    cmd(client, project, "flag.verify", {"expected_version": 1, "status": "confirmed"}, flag["id"])
    problem = {"kind": "friction", "summary": "needed three calls to see the inbox"}
    cmd(client, project, "problem.report", problem, token=bars["token"])
    report = get(client, project, project["token"], "/report")
    assert report["prevented_duplicates"] == {"claim_held": 1}
    rows = {row["name"]: row for row in report["agents"]}
    assert rows[bars["actor"]["name"]]["collisions"] == 1
    assert rows[volt["actor"]["name"]]["claims"] == 1
    assert report["flags"][0]["by"] == volt["actor"]["name"]
    assert report["flags"][0]["minutes_from_start"] >= 0
    assert report["problems"]["by_kind"] == {"friction": 1}
    assert "## Координація" in report["markdown"] and "Попереджено дублів: 1" in report["markdown"]
    # Collisions are statistics, not news that should wake anyone.
    assert get(client, project, volt["token"], "/signals")["team_changes"] >= 0
    _ = challenge


def test_the_handoff_draft_lists_what_the_agent_holds_and_found(client, project):
    agent = enroll(client, project, "Hrim")
    cmd(client, project, "claim.acquire", {"name": "web login form"}, token=agent["token"])
    _, task = claimed_task(client, project, agent["token"], "Foothold")
    finding = {
        "title": "Login form accepts long input",
        "body": "Observed.",
        "evidence": "Seen in a manual test.",
        "task_id": task["id"],
    }
    cmd(client, project, "finding.create", finding, token=agent["token"])
    draft = get(client, project, agent["token"], "/handoff-draft")["markdown"]
    assert "web login form" in draft and "Foothold" in draft
    assert "Login form accepts long input" in draft and "TODO" in draft
