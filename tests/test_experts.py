"""The expert contract, answer ratings, retries, the expert stop and the statistics."""

from .conftest import enroll, execute
from .test_notice_signals import cmd, get


def ask(client, project, asker, text="How do archive formats mark the end of data?"):
    found = get(client, project, project["token"], "/collections/challenges")["items"]
    challenge = found[0] if found else cmd(client, project, "challenge.create", {"title": "Box"})
    question = {"question": text, "challenge_id": challenge["id"]}
    return cmd(client, project, "question.ask", question, token=asker["token"])


def answer(client, project, expert, question, model="model-a", text="Look at the trailer."):
    current = get(client, project, expert["token"], f"/resources/tasks/{question['id']}")["item"]
    claimed = cmd(
        client, project, "task.claim", {"expected_version": current["version"]},
        question["id"], expert["token"],
    )  # fmt: skip
    reply = {"expected_version": claimed["version"], "answer": text, "model": model}
    return cmd(client, project, "question.answer", reply, question["id"], expert["token"])


def rate(client, project, who, question, verdict, **extra):
    return execute(
        client, project, "question.rate", {"verdict": verdict, **extra}, question["id"],
        who["token"],
    )  # fmt: skip


def test_the_contract_is_a_versioned_document_people_change(client, project):
    agent = enroll(client, project, "Pawn")
    first = get(client, project, agent["token"], "/expert-contract")
    assert first["default"] and first["version"] == 1 and "## Asking" in first["text"]
    change = {"expected_version": 1, "text": "# Contract\nAsk with the goal first."}
    denied = execute(client, project, "contract.update", change, token=agent["token"])
    assert denied.status_code == 403
    cmd(client, project, "contract.update", change)
    now = get(client, project, agent["token"], "/expert-contract")
    assert now["version"] == 2 and not now["default"] and now["text"].startswith("# Contract")
    assert get(client, project, agent["token"], "/signals")["expert_contract_version"] == 2
    state = get(client, project, agent["token"], "/agent-context")["project_state"]
    assert state["expert_contract"]["version"] == 2
    stale = execute(client, project, "contract.update", change)
    assert stale.status_code == 409 and stale.json()["current_version"] == 2


def test_two_unhelpful_answers_in_a_row_stop_the_expert(client, project):
    asker, expert = enroll(client, project, "Asker"), enroll(client, project, "Sage")
    rival = enroll(client, project, "Rival")
    question = ask(client, project, asker)
    answer(client, project, expert, question)
    reminder = get(client, project, asker["token"], "/signals")["answers_to_rate"]
    assert [item["id"] for item in reminder] == [question["id"]]
    vague = rate(client, project, asker, question, "unhelpful")
    assert vague.status_code == 422  # a reason and what was tried are required
    first = rate(
        client, project, asker, question, "unhelpful", reason="too_generic",
        tried="Checked the trailer bytes, they look normal",
    )  # fmt: skip
    assert first.status_code == 200, first.text
    back = first.json()
    assert back["status"] == "open" and back["requested_assignee_id"] == expert["actor"]["id"]
    assert "надто загально" in back["description"]
    taken = execute(
        client, project, "task.claim", {"expected_version": back["version"]}, question["id"],
        rival["token"],
    )  # fmt: skip
    assert taken.status_code == 403  # reserved for the same expert
    assert get(client, project, asker["token"], "/signals")["answers_to_rate"] == []
    answer(client, project, expert, question, text="Second try.")
    second = rate(
        client, project, asker, question, "unhelpful", reason="refused",
        tried="It declined to explain the format",
    )  # fmt: skip
    escalated = second.json()
    assert escalated["escalation"] == "human" and escalated["status"] == "open"
    people = [i["body"] for i in get(client, project, project["token"], "/attention")["items"]]
    assert any("чекає вашого рішення" in body for body in people)
    other = ask(client, project, asker, "What separates a stream cipher from a block cipher?")
    stopped = execute(
        client, project, "task.claim", {"expected_version": other["version"]}, other["id"],
        expert["token"],
    )  # fmt: skip
    assert stopped.status_code == 423 and stopped.json()["code"] == "expert_stopped"
    assert "expert_stopped" in get(client, project, expert["token"], "/signals")
    overview = get(client, project, project["token"], "/experts")
    assert overview["stopped"][0]["name"] == expert["actor"]["name"]
    assert overview["escalated"][0]["id"] == question["id"]
    assert len(overview["escalated"][0]["ratings"]) == 2
    stats = overview["stats"][0]
    assert stats["model"] == "model-a" and stats["unhelpful"] == 2 and stats["useful_share"] == 0
    assert stats["reasons"] == {"too_generic": 1, "refused": 1}

    # A person changes something, resumes the expert and gives the question back.
    resume = {"note": "switched to another model"}
    cmd(client, project, "expert.resume", resume, expert["actor"]["id"])
    reopened = cmd(client, project, "question.reopen", {"note": "try again"}, question["id"])
    assert reopened["escalation"] == "" and reopened["retry_base"] == reopened["attempts"] == 2
    answer(client, project, expert, question, model="model-b", text="Third, better.")
    assert rate(client, project, asker, question, "helpful").status_code == 200
    stats = {
        row["model"]: row for row in get(client, project, project["token"], "/experts")["stats"]
    }
    assert stats["model-b"]["helpful"] == 1 and stats["model-b"]["useful_share"] == 1


def test_helpful_resets_the_count_and_partial_allows_one_followup(client, project):
    asker, expert = enroll(client, project, "Asker"), enroll(client, project, "Sage")
    one = ask(client, project, asker)
    answer(client, project, expert, one)
    rate(client, project, asker, one, "unhelpful", reason="wrong", tried="Applied it, no change")
    answer(client, project, expert, one)
    assert rate(client, project, asker, one, "helpful").status_code == 200
    two = ask(client, project, asker, "How does a zip central directory point to entries?")
    answer(client, project, expert, two)
    unhelpful = rate(
        client, project, asker, two, "unhelpful", reason="wrong", tried="Offsets did not match"
    )
    assert unhelpful.json()["escalation"] == ""  # one in a row, not two: back to the expert
    three = ask(client, project, asker, "Why would two tools report different entry counts?")
    answer(client, project, expert, three)
    partial = rate(
        client, project, asker, three, "partial", followup="And when the archive is split?"
    ).json()
    assert partial["status"] == "open" and "split" in partial["description"]
    again = rate(client, project, asker, three, "helpful")
    assert again.status_code == 409  # rated already; a new answer gets a new rating
    only_asker = rate(client, project, expert, one, "helpful")
    assert only_asker.status_code in {403, 409}


def test_calibration_questions_need_no_challenge_and_count_separately(client, project):
    expert = enroll(client, project, "Sage")
    probe = {"question": "Why does ECB mode leak structure of the plaintext?", "calibration": True}
    denied = execute(client, project, "question.ask", probe, token=expert["token"])
    assert denied.status_code == 403
    question = cmd(client, project, "question.ask", probe)
    assert question["title"].startswith("[Калібрування]") and question["challenge_id"] is None
    answer(client, project, expert, question, model="model-c")
    assert rate(client, project, project, question, "helpful").status_code == 200
    recent = get(client, project, project["token"], "/experts")["recent"]
    assert recent[0]["calibration"] is True
    state = get(client, project, project["token"], "/agent-context")["project_state"]
    assert state["challenges_total"] == 0  # no fake challenge that would block "stop"


def test_review_fixes_for_ratings_and_question_routing(client, project):
    asker, expert = enroll(client, project, "Asker"), enroll(client, project, "Sage")
    other = enroll(client, project, "Other")
    question = ask(client, project, asker)
    answer(client, project, expert, question)
    rate(client, project, asker, question, "unhelpful", reason="wrong", tried="No effect at all")
    answer(client, project, expert, question)
    stale = rate(client, project, project, question, "helpful", attempt=1)
    assert stale.status_code == 409 and stale.json()["code"] == "stale_rating"
    assert rate(client, project, asker, question, "partial", attempt=2).status_code == 200
    # partial broke the streak: one more unhelpful answer does not stop the expert.
    two = ask(client, project, asker, "How does a tar header store the file size?")
    answer(client, project, expert, two)
    rate(client, project, asker, two, "unhelpful", reason="wrong", tried="Size did not match")
    assert "expert_stopped" not in get(client, project, expert["token"], "/signals")
    # The asker cannot reroute the retry to another expert, and a question is not "completed".
    current = get(client, project, asker["token"], f"/resources/tasks/{two['id']}")["item"]
    reroute = {"expected_version": current["version"], "recipient_id": other["actor"]["id"]}
    moved = execute(client, project, "task.assign", reroute, two["id"], asker["token"])
    assert moved.status_code == 403
    three = ask(client, project, asker, "What marks the end of a gzip member?")
    claimed = cmd(
        client, project, "task.claim", {"expected_version": three["version"]}, three["id"],
        other["token"],
    )  # fmt: skip
    done = execute(
        client, project, "task.complete",
        {"expected_version": claimed["version"], "result": "see spec"}, three["id"],
        other["token"],
    )  # fmt: skip
    assert done.status_code == 422 and done.json()["code"] == "use_answer_question"
