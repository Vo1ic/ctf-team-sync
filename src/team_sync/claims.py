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
            "note": claim.note,
            "task_id": claim.task_id,
            "version": claim.version,
            "expires_in_seconds": max(0, int((claim.expires_at - now).total_seconds())),
        }
        for claim, holder in rows
    ]


class ClaimOperations:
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
        if live and live.holder_id == actor.id:  # asking again just extends your own claim
            live.expires_at, live.version = expires, live.version + 1
            live.note = data.note or live.note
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
            task_id=data.task_id,
            expires_at=expires,
        )
        # Show it in `team` without the agent having to report activity separately.
        self._activity(db, project, actor, actor, "working", f"Напрямок: {claim.name}", None)
        return claim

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
