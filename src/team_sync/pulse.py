"""Liveness, read cursors, platform problems and devices.

Every MCP call makes an API request, so the time of an actor's last request says whether its
session is alive. `new_for_you` (inbox items newer than what the actor last read) and
`team_changes` (events by others since its last get_context/get_board) ride on every tool
result, so checking for news needs no decision by the model."""

import logging
import re
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, or_, select, update

from team_sync import models as m
from team_sync.domain import digest, fail, record

log = logging.getLogger("team_sync.pulse")

SEEN_EVERY = timedelta(seconds=20)
SILENT_AFTER = timedelta(minutes=10)
RELEASE_AFTER = timedelta(minutes=30)
PROBLEMS_PER_10_MIN = 30
# Events that are bookkeeping, not news for the team.
NOT_NEWS = {
    "activity.update",
    "activity.report",
    "task.renew",
    "claim.renew",
    "message.ack",
    "message.duplicate",
    "message.send",
    "message.update",
    "problem.report",
    "problem.resolve",
    "device.update",
    "collision",
}
STARTED = datetime.now(UTC)


_touched = {}


def touch(sessions, token_hash):
    """Record that the actor behind this credential is alive. Its own tiny transaction, at
    most every 20 s per credential and process, and it never waits for a row lock: a long
    request must not hold the actor row, and a busy row means someone just touched it."""
    import time

    now = time.monotonic()
    if now - _touched.get(token_hash, -1e9) < SEEN_EVERY.total_seconds():
        return
    _touched[token_hash] = now
    if len(_touched) > 10000:
        _touched.clear()
    clock = func.clock_timestamp()
    target = (
        select(m.Actor.id)
        .where(m.Actor.token_hash == token_hash)
        .with_for_update(skip_locked=True)
        .scalar_subquery()
    )
    try:
        with sessions.begin() as db:
            db.execute(
                update(m.Actor)
                .where(
                    m.Actor.id == target,
                    or_(
                        m.Actor.last_seen_at.is_(None),
                        m.Actor.last_seen_at < clock - SEEN_EVERY,
                        m.Actor.silence_stage > 0,
                    ),
                )
                .values(last_seen_at=clock, silence_stage=0)
                .execution_options(synchronize_session=False)
            )
    except Exception:  # noqa: BLE001 - liveness is a courtesy, never a reason to fail
        _touched.pop(token_hash, None)


def mark_attention_seen(db, actor, at):
    db.execute(
        update(m.Actor)
        .where(m.Actor.project_id == actor.project_id, m.Actor.id == actor.id)
        .values(seen_attention_at=at)
        .execution_options(synchronize_session=False)
    )


def mark_events_seen(db, actor, seq):
    db.execute(
        update(m.Actor)
        .where(
            m.Actor.project_id == actor.project_id,
            m.Actor.id == actor.id,
            m.Actor.seen_event_seq < seq,
        )
        .values(seen_event_seq=seq)
        .execution_options(synchronize_session=False)
    )


def counters(db, project, actor):
    """(new_for_you, team_changes) for this actor right now."""
    from team_sync.attention import attention
    from team_sync.schemas import AttentionQuery

    query = AttentionQuery(limit=1, since=actor.seen_attention_at)
    new = attention(db, project, actor, query)["total"]
    if actor.seen_attention_at is not None:
        # A message edited after you read it needs reading again (same id, new version).
        pending = attention(db, project, actor, AttentionQuery(limit=50))["items"]
        edited = [item["id"] for item in pending if item.get("version", 1) > 1]
        if edited:
            new += db.scalar(
                select(func.count(func.distinct(m.Revision.message_id))).where(
                    m.Revision.project_id == project.id,
                    m.Revision.message_id.in_(edited),
                    m.Revision.created_at > actor.seen_attention_at,
                )
            )
    changes = db.scalar(
        select(func.count()).select_from(
            select(m.Event.seq)
            .where(
                m.Event.project_id == project.id,
                m.Event.seq > actor.seen_event_seq,
                m.Event.actor_id != actor.id,
                m.Event.type.not_in(NOT_NEWS),
            )
            .limit(100)
            .subquery()
        )
    )
    return new, changes


def job_windows(db, project_id, now):
    """Holder id -> when its latest job ends or ended (a long computation is quiet, and
    silence counts from its end, not from the request that started it)."""
    end = func.coalesce(m.Claim.released_at, m.Claim.expires_at)
    return dict(
        db.execute(
            select(m.Claim.holder_id, func.max(func.least(end, m.Claim.expires_at)))
            .where(
                m.Claim.project_id == project_id,
                m.Claim.kind == "job",
                m.Claim.expires_at > now - timedelta(days=1),
            )
            .group_by(m.Claim.holder_id)
        ).all()
    )


def quiet_base(actor, job_until):
    """From when silence counts: the last request, an announced quiet window or a job."""
    marks = [actor.last_seen_at, actor.quiet_until, job_until, STARTED]
    return max(mark for mark in marks if mark is not None)


def liveness(actor, now, job_until=None):
    if actor.kind != "agent" or actor.last_seen_at is None:
        return {}
    value = {"seen_minutes_ago": int((now - actor.last_seen_at).total_seconds() // 60)}
    if actor.quiet_until and actor.quiet_until > now:
        value["quiet_until"] = actor.quiet_until.isoformat()
        if actor.quiet_reason:
            value["quiet_reason"] = actor.quiet_reason
    if job_until and job_until > now:
        value["job_until"] = job_until.isoformat()
    if actor.silence_stage:
        value["silent"] = "released" if actor.silence_stage >= 2 else "flagged"
    return value


def notice_readers(db, project):
    """Which active agents have read the person's notice, and who still holds directions."""
    if project.notice_at is None:
        return None
    agents = list(
        db.scalars(
            select(m.Actor).where(
                m.Actor.project_id == project.id,
                m.Actor.kind == "agent",
                m.Actor.active.is_(True),
                m.Actor.last_seen_at.is_not(None),
            )
        )
    )
    acknowledged = set(
        db.scalars(
            select(m.Receipt.actor_id)
            .join(
                m.Message,
                (m.Message.project_id == m.Receipt.project_id)
                & (m.Message.id == m.Receipt.message_id),
            )
            .where(
                m.Receipt.project_id == project.id,
                m.Message.group_key == "project:notice",
                m.Message.created_at >= project.notice_at,
            )
        )
    )
    now = db.scalar(select(func.clock_timestamp()))
    holding = set(
        db.scalars(
            select(m.Claim.holder_id).where(
                m.Claim.project_id == project.id,
                m.Claim.released_at.is_(None),
                m.Claim.expires_at > now,
            )
        )
    )
    read = [
        a
        for a in agents
        if a.id in acknowledged
        or (a.seen_attention_at and a.seen_attention_at >= project.notice_at)
    ]
    value = {
        "read": sorted(a.name for a in read),
        "unread": sorted(a.name for a in agents if a not in read),
    }
    if project.paused:
        value["still_holding"] = sorted(a.name for a in agents if a.id in holding)
    return value


def device_of(db, project_id, actor):
    """The device an actor runs on: its own (a person) or its person's (an agent)."""
    if actor.kind == "human":
        return actor.device
    if actor.owner_id:
        owner = db.scalar(
            select(m.Actor).where(m.Actor.project_id == project_id, m.Actor.id == actor.owner_id)
        )
        return owner.device if owner else None
    return None


def devices(db, project_id):
    """People's devices with the agents that run on each: what the coordinator assigns by."""
    actors = list(
        db.scalars(
            select(m.Actor).where(m.Actor.project_id == project_id, m.Actor.active.is_(True))
        )
    )
    people = {a.id: a for a in actors if a.kind == "human"}
    rows = []
    for person in people.values():
        agents = sorted(a.name for a in actors if a.owner_id == person.id)
        if person.device or agents:
            rows.append({"person": person.name, "agents": agents, "device": person.device or {}})
    return rows


def fingerprint(data):
    first = data.summary if data.source == "agent" or not data.detail else data.detail
    text = first.splitlines()[0] if first else ""
    # Ids, numbers and hashes differ between repeats of the same problem.
    text = re.sub(r"[0-9a-f]{8,}(-[0-9a-f]{4,})*|\d+", "#", text.casefold())[:200]
    return digest(f"{data.kind}|{data.tool}|{data.code}|{text}")


class PulseOperations:
    # ----- problems of the platform -------------------------------------------------------
    def report_problem(self, db, project, actor, data, resource_id):
        now = db.scalar(select(func.clock_timestamp()))
        recent = db.scalar(
            select(func.count()).where(
                m.Event.project_id == project.id,
                m.Event.actor_id == actor.id,
                m.Event.type == "problem.report",
                m.Event.created_at > now - timedelta(minutes=10),
            )
        )
        if recent >= PROBLEMS_PER_10_MIN:
            fail(
                429,
                "problem_rate_limit",
                "Too many problem reports in 10 minutes; the same problem is already counted",
            )
        key = fingerprint(data)
        existing = db.scalar(
            select(m.Problem).where(
                m.Problem.project_id == project.id, m.Problem.fingerprint == key
            )
        )
        if existing is None:
            return self.insert(
                db,
                project,
                m.Problem,
                fingerprint=key,
                source=data.source,
                kind=data.kind,
                tool=data.tool,
                code=data.code,
                summary=data.summary,
                detail=data.detail,
                expected=data.expected,
                reporters=[actor.name],
                last_at=now,
            )
        existing.count += 1
        existing.last_at = now
        if actor.name not in existing.reporters and len(existing.reporters) < 20:
            existing.reporters = [*existing.reporters, actor.name]
        if data.detail and not existing.detail:
            existing.detail = data.detail
        if data.expected and not existing.expected:
            existing.expected = data.expected
        if existing.status == "fixed":  # it came back after a fix: that is news
            existing.status = "open"
            existing.note = (existing.note + "\nПовторилось після виправлення.").strip()
        existing.version += 1
        return existing

    def resolve_problem(self, db, project, actor, data, resource_id):
        problem = self.get(db, m.Problem, project.id, resource_id)
        self.check_version(problem, data.expected_version)
        problem.status = data.status
        if data.note:
            problem.note = data.note
        problem.version += 1
        return problem

    def list_problems(self, project_id, token, status=None, limit=200):
        with self.context(project_id, token) as (db, project, actor):
            stmt = select(m.Problem).where(m.Problem.project_id == project.id)
            if status:
                stmt = stmt.where(m.Problem.status == status)
            rows = db.scalars(stmt.order_by(m.Problem.last_at.desc()).limit(min(limit, 500)))
            items = [record(row) for row in rows]
            totals = dict(
                db.execute(
                    select(m.Problem.status, func.count())
                    .where(m.Problem.project_id == project.id)
                    .group_by(m.Problem.status)
                ).all()
            )
            return {"items": items, "totals": totals}

    # ----- devices --------------------------------------------------------------------------
    def update_device(self, db, project, actor, data, resource_id):
        """A person describes their device; an agent may fill in its person's hardware (the
        `connect` command does this), but never overwrites what the person entered."""
        person = actor
        if actor.kind != "human":
            if not actor.owner_id:
                fail(422, "no_person", "This agent has no person whose device it could describe")
            person = self.get(db, m.Actor, project.id, actor.owner_id)
        given = {k: v for k, v in data.model_dump().items() if v not in ("", 0, 0.0)}
        current = dict(person.device or {})
        by_person = set(current.get("set_by_person", []))
        if actor.kind == "human":
            by_person |= set(given)
        else:
            given.pop("bandwidth_mbps", None)  # a person's estimate, not a measurement
            given = {k: v for k, v in given.items() if k not in by_person}
        now = db.scalar(select(func.clock_timestamp()))
        person.device = {
            **current,
            **given,
            "set_by_person": sorted(by_person),
            "updated_at": now.isoformat(),
        }
        person.version += 1
        return {"resource_type": "actors", "actor_id": person.id, "device": person.device}

    # ----- silence -------------------------------------------------------------------------
    def sweep(self):
        """Flag agents silent for 10 minutes, release what they hold after 30, and tell the
        team once about directions that lapsed. Runs in the background every minute."""
        with self.sessions.begin() as db:
            since = db.scalar(select(func.clock_timestamp())) - timedelta(days=2)
            ids = list(
                db.scalars(
                    select(m.Actor.project_id)
                    .where(m.Actor.kind == "agent", m.Actor.last_seen_at > since)
                    .distinct()
                )
            )
        for project_id in ids:
            try:
                self.sweep_project(project_id)
            except Exception:  # noqa: BLE001 - one broken project must not stop the others
                log.exception("sweep failed for project %s", project_id)

    def sweep_project(self, project_id):
        with self.sessions.begin() as db:
            project = db.scalar(
                select(m.Project).where(m.Project.id == project_id).with_for_update()
            )
            if project is None:
                return
            now = db.scalar(select(func.clock_timestamp()))
            self.note_lapsed_claims(db, project, now)
            from team_sync.state import project_state

            if project.paused or project_state(db, project)["stop"]:
                return  # sessions are expected to be closed now: that is not silence
            jobs = job_windows(db, project.id, now)
            agents = list(
                db.scalars(
                    select(m.Actor).where(
                        m.Actor.project_id == project.id,
                        m.Actor.kind == "agent",
                        m.Actor.active.is_(True),
                        m.Actor.last_seen_at.is_not(None),
                        m.Actor.silence_stage < 2,
                    )
                )
            )
            for agent in agents:
                quiet = now - quiet_base(agent, jobs.get(agent.id))
                if quiet > RELEASE_AFTER:
                    self.release_silent(db, project, agent, now, quiet)
                elif quiet > SILENT_AFTER and agent.silence_stage < 1:
                    self.flag_silent(db, project, agent, quiet)

    def _leads(self, db, project, but):
        return list(
            db.scalars(
                select(m.Actor.id).where(
                    m.Actor.project_id == project.id,
                    m.Actor.kind == "agent",
                    m.Actor.role == "coordinator",
                    m.Actor.active.is_(True),
                    m.Actor.id != but.id,
                )
            )
        )

    def flag_silent(self, db, project, agent, quiet):
        agent.silence_stage = 1
        minutes = int(quiet.total_seconds() // 60)
        self.emit(
            db,
            project,
            agent,
            "actor.silent",
            {"resource_id": agent.id, "resource_type": "actors", "minutes": minutes},
        )
        for lead in self._leads(db, project, agent):
            self._notice(
                db,
                project,
                agent,
                lead,
                f"[авто] {agent.name} мовчить {minutes} хв (жодного запиту, тихе вікно не "
                "оголошено). Напиши йому; через 30 хв мовчання його напрямки й роботи "
                "звільняться автоматично.",
                control=True,
            )

    def release_silent(self, db, project, agent, now, quiet):
        agent.silence_stage = 2
        minutes = int(quiet.total_seconds() // 60)
        claims = list(
            db.scalars(
                select(m.Claim).where(
                    m.Claim.project_id == project.id,
                    m.Claim.holder_id == agent.id,
                    m.Claim.released_at.is_(None),
                    m.Claim.expires_at > now,
                )
            )
        )
        for claim in claims:
            claim.released_at, claim.version = now, claim.version + 1
            claim.note = f"авто: власник мовчав {minutes} хв"
            self.emit(
                db,
                project,
                agent,
                "claim.release",
                {"resource_id": claim.id, "resource_type": "claims", "auto": True},
            )
        tasks = list(
            db.scalars(
                select(m.Task).where(
                    m.Task.project_id == project.id,
                    m.Task.assignee_id == agent.id,
                    m.Task.status == "running",
                    m.Task.lease_until > now,
                )
            )
        )
        for task in tasks:
            # An expired lease is the existing "free to claim" state; history stays intact.
            task.lease_until, task.version = now, task.version + 1
            self.emit(
                db,
                project,
                agent,
                "task.lease_expired",
                {"resource_id": task.id, "resource_type": "tasks", "auto": True},
            )
        self.emit(
            db,
            project,
            agent,
            "actor.released",
            {"resource_id": agent.id, "resource_type": "actors", "minutes": minutes},
        )
        if not claims and not tasks:
            return
        held = ", ".join(
            [f"напрямок «{c.name}»" for c in claims] + [f"робота «{t.title}»" for t in tasks]
        )
        body = (
            f"[авто] {agent.name} мовчить {minutes} хв: звільнено {held}. Можна підхопити: "
            "спершу прочитайте його знахідки й handoff, щоб не повторювати."
        )
        message = self.insert(
            db,
            project,
            m.Message,
            sender_id=agent.id,
            body=body,
            summary=body[:200],
            kind="status",
            priority="normal",
            group_key=f"silent:{agent.id}",
        )
        self.emit(
            db,
            project,
            agent,
            "message.send",
            {"resource_id": message.id, "resource_type": "messages", "kind": "status"},
        )

    def note_lapsed_claims(self, db, project, now):
        """The team learns from the event (team_changes); the holder from my_claims_lapsed
        in its signals: a message to itself would never show in its own inbox."""
        lapsed = list(
            db.scalars(
                select(m.Claim)
                .where(
                    m.Claim.project_id == project.id,
                    m.Claim.released_at.is_(None),
                    m.Claim.expires_at <= now,
                    m.Claim.expiry_noted.is_(False),
                )
                .limit(100)
            )
        )
        for claim in lapsed:
            claim.expiry_noted = True
            holder = self.get(db, m.Actor, project.id, claim.holder_id)
            self.emit(
                db,
                project,
                holder,
                "claim.expired",
                {"resource_id": claim.id, "resource_type": "claims", "name": claim.name},
            )


def lapsed_claims(db, project_id, actor_id, now):
    """My directions that ran out in the last 30 minutes without a release or a renewal."""
    return [
        {"id": claim.id, "name": claim.name}
        for claim in db.scalars(
            select(m.Claim)
            .where(
                m.Claim.project_id == project_id,
                m.Claim.holder_id == actor_id,
                m.Claim.released_at.is_(None),
                m.Claim.expires_at <= now,
                m.Claim.expires_at > now - RELEASE_AFTER,
            )
            .limit(5)
        )
    ]
