"""Project-level work state: the one place that says "everything is solved, stop"."""

from sqlalchemy import func, select

from team_sync import models as m

STOP_TEXT = (
    "Усі завдання розв'язано й флаги підтверджено. Не беріть і не приєднуйтесь до нових "
    "робіт: завершіть або відпустіть те, що тримаєте, опублікуйте підсумок і зупиніться."
)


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
    stop = bool(uses_flags and total and solved >= total)
    state = {
        "work_state": "solved" if stop else "active" if total else "empty",
        "stop": stop,
        "challenges_total": total,
        "challenges_solved": solved,
        "open_tasks": open_work,
        "in_review": in_review,
    }
    if stop:
        state["instruction"] = STOP_TEXT
    return state
