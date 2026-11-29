"""Who a message is for when the sender names a group instead of a person."""

from sqlalchemy import select

from team_sync import models as m
from team_sync.claims import active_claims, name_key
from team_sync.domain import fail

ROLES = {"coordinator", "worker", "observer"}


def resolve(core, db, project, actor, audience, now):
    """Active participants (never the sender) an audience such as `task:<id>`,
    `claim:<name>` or `role:coordinator` stands for. Returns (ids, label)."""
    kind, _, value = audience.partition(":")
    value = value.strip()
    ids = set()
    if kind == "task":
        task = core.get(db, m.Task, project.id, value)
        if task.assignee_id:
            ids.add(task.assignee_id)
        ids.update(
            db.scalars(
                select(m.TaskParticipant.actor_id).where(
                    m.TaskParticipant.project_id == project.id,
                    m.TaskParticipant.task_id == task.id,
                )
            )
        )
        label = f"everyone on «{task.title}»"
    elif kind == "claim":
        key = name_key(value)
        for claim in active_claims(db, project.id, now, limit=5000):
            # An exact id, or a name fragment long enough not to match everything.
            if claim["id"] == value or (len(key) >= 3 and key in name_key(claim["name"])):
                ids.add(claim["holder_id"])
        label = f"holders of «{value}»"
    elif kind == "role" and value in ROLES:
        # The owner leads the project too: "role:coordinator" means "whoever decides".
        roles = {"owner", "coordinator"} if value == "coordinator" else {value}
        ids.update(
            db.scalars(
                select(m.Actor.id).where(m.Actor.project_id == project.id, m.Actor.role.in_(roles))
            )
        )
        label = f"role {value}"
    elif kind == "role" and value in {"agents", "humans"}:
        ids.update(
            db.scalars(
                select(m.Actor.id).where(
                    m.Actor.project_id == project.id,
                    m.Actor.kind == ("agent" if value == "agents" else "human"),
                )
            )
        )
        label = value
    elif kind == "role" and value == "experts":
        ids.update(core.active_expert_ids(db, project.id, now))
        label = "experts"
    else:
        fail(
            422,
            "bad_audience",
            "audience is task:<id>, claim:<name or id>, or role:coordinator|worker|agents|"
            "humans|experts",
        )
    active = set(
        db.scalars(
            select(m.Actor.id).where(
                m.Actor.project_id == project.id,
                m.Actor.active.is_(True),
                m.Actor.id.in_(ids or {""}),
            )
        )
    )
    active.discard(actor.id)
    if not active:
        fail(404, "no_recipients", f"Nobody to send to: {label} has no other active participant")
    return sorted(active), label
