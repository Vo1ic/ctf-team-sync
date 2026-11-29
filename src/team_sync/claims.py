"""Directions (claims) and the scope confirmation: light coordination primitives.

A claim is a name, an owner and an expiry that every participant sees. It replaces the
"I am doing X" chat messages that other agents miss until they have duplicated the work."""

import re

from sqlalchemy import func, select

from team_sync import models as m
from team_sync.domain import fail

MAX_ACTIVE_PER_ACTOR = 6


def name_key(name):
    """Same direction written differently ("Full TCP scan!", "full tcp  scan") collides."""
    return re.sub(r"[^0-9a-zа-яіїєґ]+", " ", name.casefold()).strip()[:120]


def words(name):
    """Meaningful words of a direction name, without the `hypothesis:`-style prefix."""
    stop = {"the", "and", "for", "job", "hypothesis", "direction", "run", "with"}
    return {w for w in name_key(name).split() if len(w) >= 3 and w not in stop}


def overlap(a, b):
    return len(a & b) / max(1, len(a | b))


def active_claims(db, project_id, now, me_id=None, limit=300):
    rows = db.execute(
        select(m.Claim, m.Actor.name)
        .join(
            m.Actor, (m.Actor.project_id == m.Claim.project_id) & (m.Actor.id == m.Claim.holder_id)
        )
        .where(
            m.Claim.project_id == project_id,
            m.Claim.released_at.is_(None),
            m.Claim.expires_at > now,
        )
        .order_by(m.Claim.created_at)
        .limit(limit)
    ).all()
    return [
        {
            "id": claim.id,
            "name": claim.name,
            "holder": holder,
            "holder_id": claim.holder_id,
            "mine": claim.holder_id == me_id,
            "kind": claim.kind,
            "resource": claim.resource,
            "note": claim.note,
            "task_id": claim.task_id,
            "version": claim.version,
            "expires_in_seconds": max(0, int((claim.expires_at - now).total_seconds())),
        }
        for claim, holder in rows
    ]


class ClaimOperations:
    def signals(self, project_id, token):
        """A tiny status an agent can check cheaply and often: what needs it right now."""
        from team_sync.attention import attention
        from team_sync.pulse import counters, lapsed_claims, notice_readers
        from team_sync.schemas import AttentionQuery
        from team_sync.state import project_state

        with self.context(project_id, token) as (db, project, actor):
            now = db.scalar(select(func.clock_timestamp()))
            inbox = attention(db, project, actor, AttentionQuery(limit=1))
            state = project_state(db, project)
            mine = [
                c for c in active_claims(db, project.id, now, actor.id, limit=5000) if c["mine"]
            ]
            expiring = [
                {"id": c["id"], "name": c["name"], "version": c["version"]}
                for c in mine
                if c["expires_in_seconds"] < 180
            ]
            held = {name_key(c["name"]) for c in mine}
            lapsed = [
                c
                for c in lapsed_claims(db, project.id, actor.id, now)
                if name_key(c["name"]) not in held  # taken again since: not lapsed any more
            ]
            new_for_you, team_changes = counters(db, project, actor)
            newest = inbox["items"][0] if inbox["items"] else None
            found = {
                "new_for_you": new_for_you,
                "team_changes": team_changes,
                "unread": inbox["total"],
                "urgent": inbox["urgent_total"],
                "from_humans": inbox["from_humans_total"],
                "newest": (
                    {
                        "id": newest["id"],
                        "at": newest["created_at"],
                        "summary": newest.get("summary") or newest["body"][:100],
                    }
                    if newest
                    else None
                ),
                "stop": state["stop"],
                "paused": bool(state.get("paused")),
                "notice": state.get("notice"),
                "scope_approved": state.get("scope_approved"),
                "my_claims_expiring": expiring,
                "my_claims_lapsed": lapsed,
                "dev_mode": state["dev_mode"],
                "answers_to_rate": self.answers_to_rate(db, project, actor),
                "expert_contract_version": project.expert_contract_version,
                "server_time": now.isoformat(),
            }
            if actor.expert_stopped_at is not None:
                found["expert_stopped"] = {
                    "at": actor.expert_stopped_at.isoformat(),
                    "reason": actor.expert_stop_reason[:400],
                }
            if actor.role in {"owner", "coordinator"}:
                found["review_due"] = state["review_due"]
                found["silent"] = sorted(
                    db.scalars(
                        select(m.Actor.name).where(
                            m.Actor.project_id == project.id,
                            m.Actor.kind == "agent",
                            m.Actor.active.is_(True),
                            m.Actor.silence_stage > 0,
                        )
                    )
                )
            if found["notice"] and (actor.kind == "human" or actor.role == "coordinator"):
                found["notice"] = {**found["notice"], "readers": notice_readers(db, project)}
            return found

    def list_claims(self, project_id, token):
        with self.context(project_id, token) as (db, project, actor):
            now = db.scalar(select(func.clock_timestamp()))
            return {"items": active_claims(db, project.id, now, actor.id, limit=100)}

    def acquire_claim(self, db, project, actor, data, resource_id):
        now = db.scalar(select(func.clock_timestamp()))
        key = name_key(data.name)
        if not key:
            fail(422, "bad_claim_name", "Give the direction a name with letters or digits")
        if data.task_id:
            self.get(db, m.Task, project.id, data.task_id)
        from datetime import timedelta

        expires = now + timedelta(seconds=data.ttl_seconds)
        live = db.scalar(
            select(m.Claim).where(
                m.Claim.project_id == project.id,
                m.Claim.name_key == key,
                m.Claim.released_at.is_(None),
                m.Claim.expires_at > now,
            )
        )
        resource_key = name_key(data.resource) if data.resource else ""
        if not data.allow_overlap:
            self.refuse_overlap(db, project, actor, data, key, resource_key, now)
        if live and live.holder_id == actor.id:  # asking again just extends your own claim
            live.expires_at, live.version = expires, live.version + 1
            live.note = data.note or live.note
            if resource_key:
                live.resource, live.kind = resource_key, data.kind
            return live
        if live:
            holder = self.get(db, m.Actor, project.id, live.holder_id)
            fail(
                409,
                "claim_held",
                f"«{live.name}» is held by {holder.name} for another "
                f"{int((live.expires_at - now).total_seconds() // 60)} min. Take a different "
                "direction, join their work, or message them.",
                holder=holder.name,
                holder_id=holder.id,
                claim_id=live.id,
                note=live.note,
                expires_at=live.expires_at.isoformat(),
            )
        mine = db.scalar(
            select(func.count()).where(
                m.Claim.project_id == project.id,
                m.Claim.holder_id == actor.id,
                m.Claim.released_at.is_(None),
                m.Claim.expires_at > now,
            )
        )
        if mine >= MAX_ACTIVE_PER_ACTOR:
            fail(
                429,
                "too_many_claims",
                f"You already hold {mine} directions; release one before taking another",
            )
        claim = self.insert(
            db,
            project,
            m.Claim,
            name=data.name.strip(),
            name_key=key,
            holder_id=actor.id,
            note=data.note,
            resource=resource_key,
            kind=data.kind,
            task_id=data.task_id,
            expires_at=expires,
        )
        # Show it in `team` without the agent having to report activity separately.
        self._activity(db, project, actor, actor, "working", f"Напрямок: {claim.name}", None)
        return claim

    def refuse_overlap(self, db, project, actor, data, key, resource_key, now):
        """Another participant already works on the same resource or a very similar direction
        under a different name: that is how the same computation got started three times."""
        mine = words(data.name)
        for other in db.scalars(
            select(m.Claim).where(
                m.Claim.project_id == project.id,
                m.Claim.released_at.is_(None),
                m.Claim.expires_at > now,
                m.Claim.holder_id != actor.id,
                m.Claim.name_key != key,
            )
        ):
            same_resource = bool(resource_key) and other.resource == resource_key
            # Strictly more than half the words: "nmap scan web" and "nmap scan smb" differ.
            similar = len(mine) >= 2 and overlap(mine, words(other.name)) > 0.5
            if not (same_resource or similar):
                continue
            holder = self.get(db, m.Actor, project.id, other.holder_id)
            fail(
                409,
                "claim_overlap",
                f"«{other.name}» held by {holder.name} "
                f"{'works on the same resource' if same_resource else 'is very similar'}. "
                "Join them, take a different angle, or set allow_overlap=true if yours "
                "really differs.",
                holder=holder.name,
                holder_id=holder.id,
                claim_id=other.id,
                claim=other.name,
                note=other.note,
                expires_at=other.expires_at.isoformat(),
            )

    def _own_claim(self, db, project, actor, resource_id, version):
        claim = self.get(db, m.Claim, project.id, resource_id)
        if claim.holder_id != actor.id and actor.role not in {"owner", "coordinator"}:
            fail(403, "not_holder", "Only the holder or a coordinator can change this claim")
        self.check_version(claim, version)
        return claim

    def renew_claim(self, db, project, actor, data, resource_id):
        from datetime import timedelta

        claim = self._own_claim(db, project, actor, resource_id, data.expected_version)
        now = db.scalar(select(func.clock_timestamp()))
        if claim.released_at is not None:
            fail(409, "claim_released", "This claim was released; acquire it again")
        if claim.expires_at <= now:
            # Someone else may already hold the name: expiry ends ownership, ask again.
            fail(409, "claim_expired", "This claim expired; acquire the direction again")
        claim.expires_at = now + timedelta(seconds=data.ttl_seconds)
        if data.note is not None:
            claim.note = data.note
        claim.version += 1
        return claim

    def release_claim(self, db, project, actor, data, resource_id):
        claim = self._own_claim(db, project, actor, resource_id, data.expected_version)
        if claim.released_at is None:
            claim.released_at = db.scalar(select(func.clock_timestamp()))
            if data.note:
                claim.note = data.note
            claim.version += 1
            if claim.holder_id != actor.id:  # someone else stopped it: its owner must hear that
                self._notice(
                    db,
                    project,
                    actor,
                    claim.holder_id,
                    f"{actor.name} released your direction «{claim.name}»"
                    + (f": {data.note}" if data.note else "."),
                    None,
                    "status",
                    "urgent",
                )
        return claim

    # ----- scope --------------------------------------------------------------------------
    def approve_scope(self, db, project, actor, data, resource_id):
        if actor.kind != "human":
            fail(403, "human_required", "Only a person can confirm the scope")
        from team_sync.state import scope_digest

        project.scope_approved_by_id = actor.id
        project.scope_approved_at = db.scalar(select(func.clock_timestamp()))
        project.scope_note = data.note
        project.scope_rules_digest = scope_digest(project)
        project.version += 1
        return project

    def revoke_scope(self, db, project, actor, data, resource_id):
        if actor.kind != "human":
            fail(403, "human_required", "Only a person can withdraw the scope")
        project.scope_approved_by_id, project.scope_approved_at = None, None
        project.scope_note, project.scope_rules_digest = data.note, ""
        project.version += 1
        return project

    # ----- notice and pause ---------------------------------------------------------------
    def post_notice(self, db, project, actor, data, resource_id):
        """A person speaks to everyone: pinned in project_state until cleared, and sent as an
        urgent broadcast so it also reaches inboxes. pause=true asks agents to stop and hand
        over."""
        if actor.kind != "human":
            fail(403, "human_required", "Only a person can post a project notice or pause work")
        from team_sync.attention import create_message
        from team_sync.schemas import MessageCreate

        project.notice_text = data.text
        project.notice_at = db.scalar(select(func.clock_timestamp()))
        project.notice_by_id = actor.id
        project.paused = data.pause
        project.version += 1
        prefix = "ПАУЗА: " if data.pause else "Повідомлення: "
        message = create_message(
            self,
            db,
            project,
            actor,
            MessageCreate(
                body=prefix + data.text,
                summary=(prefix + data.text)[:200],
                kind="status",
                priority="urgent",
                group_key="project:notice",
                deduplicate=False,
            ),
        )
        self.emit_message(db, project, actor, message)
        return project

    def emit_message(self, db, project, actor, message):
        """Notice messages also reach adapters that follow message.send events."""
        self.emit(
            db,
            project,
            actor,
            "message.send",
            {
                "resource_id": message.id,
                "resource_type": "messages",
                "kind": message.kind,
                "priority": message.priority,
            },
        )

    def clear_notice(self, db, project, actor, data, resource_id):
        if actor.kind != "human":
            fail(403, "human_required", "Only a person can clear the notice or resume work")
        from team_sync.attention import create_message
        from team_sync.schemas import MessageCreate

        was_paused = project.paused
        project.notice_text, project.notice_at, project.notice_by_id = "", None, None
        project.paused = False
        project.version += 1
        message = create_message(
            self,
            db,
            project,
            actor,
            MessageCreate(
                body=("Пауза знята: продовжуйте. " if was_paused else "Повідомлення знято. ")
                + data.note,
                summary="Пауза знята: продовжуйте" if was_paused else "Повідомлення знято",
                kind="status",
                priority="urgent",
                group_key="project:notice",
                deduplicate=False,
            ),
        )
        self.emit_message(db, project, actor, message)
        return project
