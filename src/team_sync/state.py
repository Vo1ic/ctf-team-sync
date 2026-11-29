"""Project-level work state: the one place that says "everything is solved, stop"."""

import hashlib
from datetime import timedelta

from sqlalchemy import func, select

from team_sync import models as m

REVIEW_EVERY = timedelta(minutes=30)
REVIEW_PREFIX = "REVIEW:"

SCOPE_TEXT = (
    "Scope ще не підтверджено людиною. До підтвердження не виконуй жодних дій проти цілі: "
    "лише читай, плануй і готуй; питай людину, що саме дозволено."
)

CHANGED_TEXT = (
    "Правила проєкту змінено після того, як людина підтвердила scope: потрібне нове "
    "підтвердження. До нього не виконуй дій проти цілі."
)

PAUSE_TEXT = (
    "Людина призупинила роботу: закінчи поточний атомарний крок, опублікуй знахідки, візьми "
    "get_handoff_draft, доповни й збережи його як notes/handoff/<позивний>.md, звільни "
    "напрямки й чекай через await_work, поки паузу не знімуть. Нових дій проти цілі не "
    "починай."
)

STOP_TEXT = (
    "Усі завдання розв'язано й флаги підтверджено. Не беріть і не приєднуйтесь до нових "
    "робіт: завершіть або відпустіть те, що тримаєте, опублікуйте підсумок і зупиніться."
)


def scope_digest(project):
    """What the person agreed to: the project's rules and briefing at that moment."""
    text = f"{project.rules or ''}\x00{project.briefing or ''}"
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def project_state(db, project):
    """work_state: empty | active | solved. `stop` is true only when the project uses flags,
    has challenges, and every challenge has a confirmed flag and no candidate still waiting."""
    total = db.scalar(select(func.count()).where(m.Challenge.project_id == project.id)) or 0
    rows = db.execute(
        select(m.Flag.challenge_id, m.Flag.verification_status).where(
            m.Flag.project_id == project.id, m.Flag.challenge_id.is_not(None)
        )
    ).all()
    confirmed = {cid for cid, status in rows if status == "confirmed"}
    waiting = {cid for cid, status in rows if status == "unverified"}
    solved = len(confirmed - waiting)
    open_work = (
        db.scalar(
            select(func.count()).where(
                m.Task.project_id == project.id,
                m.Task.kind == "work",
                m.Task.status.in_(["open", "running"]),
            )
        )
        or 0
    )
    in_review = (
        db.scalar(
            select(func.count()).where(m.Task.project_id == project.id, m.Task.status == "review")
        )
        or 0
    )
    uses_flags = bool((project.capabilities or {}).get("flags"))
    now = db.scalar(select(func.clock_timestamp()))
    last_review = db.scalar(
        select(func.max(m.Log.created_at)).where(
            m.Log.project_id == project.id, m.Log.body.startswith(REVIEW_PREFIX)
        )
    )
    stop = bool(uses_flags and total and solved >= total)
    state = {
        "work_state": "solved" if stop else "active" if total else "empty",
        "stop": stop,
        "challenges_total": total,
        "challenges_solved": solved,
        "open_tasks": open_work,
        "in_review": in_review,
        # The coordinator owes the team a full analysis every 30 minutes of active work.
        "last_review_at": last_review.isoformat() if last_review else None,
        "review_due": bool(
            total and not stop and (last_review is None or now - last_review > REVIEW_EVERY)
        ),
    }
    # Dev mode (on unless switched off): agents also report platform problems and friction.
    state["dev_mode"] = bool((project.capabilities or {}).get("dev_mode", True))
    from team_sync import contract

    state["expert_contract"] = contract.summary(project)
    if stop:
        state["instruction"] = STOP_TEXT
    if project.paused:
        state["work_state"] = "paused"
        state["paused"] = True
        state["pause_instruction"] = PAUSE_TEXT
    if project.notice_at is not None:
        who = db.scalar(select(m.Actor.name).where(m.Actor.id == project.notice_by_id))
        state["notice"] = {
            "text": project.notice_text,
            "at": project.notice_at.isoformat(),
            "by": who,
            "pause": bool(project.paused),
        }
    gate = project.profile == "research" or bool((project.capabilities or {}).get("scope_gate"))
    if gate:
        given = project.scope_approved_at is not None
        approved = given and project.scope_rules_digest == scope_digest(project)
        state["scope_approved"] = approved
        if given and not approved:
            state["scope_instruction"] = CHANGED_TEXT
        if approved:
            approver = db.scalar(
                select(m.Actor.name).where(m.Actor.id == project.scope_approved_by_id)
            )
            state["scope"] = {
                "by": approver,
                "at": project.scope_approved_at.isoformat(),
                "note": project.scope_note or "",
            }
        elif not given:
            state["scope_instruction"] = SCOPE_TEXT
    return state
