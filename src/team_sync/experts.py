"""Answer ratings, retries, the expert stop and the expert contract.

An answer is rated by its asker. An unhelpful one goes back to the same expert once; two
unhelpful answers in a row stop that expert and the question waits for a person, who
changes the model or the contract and resumes. Every answer records its model and contract
version, so the statistics show what actually helps."""

from collections import defaultdict

from sqlalchemy import func, select

from team_sync import contract
from team_sync import models as m
from team_sync.domain import fail, record

STRIKES_TO_STOP = 2
ATTEMPTS_PER_QUESTION = 2
LEADS = {"owner", "coordinator"}
CALIBRATION_PREFIX = "[Калібрування]"
REASONS = {
    "refused": "відмовився відповідати",
    "too_generic": "надто загально",
    "off_topic": "не про те",
    "wrong": "неправильно",
    "incomplete": "неповно",
    "other": "інше",
}


def tries_left(question):
    return question.attempts - question.retry_base < ATTEMPTS_PER_QUESTION


def lead_human(actor):
    return actor.kind == "human" and actor.role in LEADS


class ExpertOperations:
    def _question(self, db, project, resource_id):
        question = self.get(db, m.Task, project.id, resource_id)
        if question.kind != "question":
            fail(422, "not_a_question", "This operation works on expert questions only")
        return question

    def _humans(self, db, project):
        return list(
            db.scalars(
                select(m.Actor.id).where(
                    m.Actor.project_id == project.id,
                    m.Actor.kind == "human",
                    m.Actor.role.in_(LEADS),
                    m.Actor.active.is_(True),
                )
            )
        )

    def _reoffer(self, db, project, actor, question, expert_id, why):
        question.status, question.assignee_id, question.lease_until = "open", None, None
        question.requested_assignee_id = expert_id
        base = question.description or question.title
        question.description = f"{base}\n\n---\n{why}"[:20000]
        if expert_id:
            self._notice(
                db,
                project,
                actor,
                expert_id,
                f"Питання «{question.title}» повернулося до тебе (спроба "
                f"{question.attempts - question.retry_base + 1} з {ATTEMPTS_PER_QUESTION}): "
                f"{why[:600]}",
                question,
                "assignment",
                "urgent",
                control=True,
            )

    def _escalate(self, db, project, actor, question, why):
        question.status, question.assignee_id, question.lease_until = "open", None, None
        question.requested_assignee_id = None
        question.escalation = "human"
        for person in self._humans(db, project):
            if person != actor.id:
                self._notice(
                    db,
                    project,
                    actor,
                    person,
                    f"Питання до експерта чекає вашого рішення: «{question.title}». {why} "
                    "Змініть модель експерта або контракт (веб «Питання»), потім поверніть "
                    "питання експертам або закрийте його.",
                    question,
                    "approval",
                    "urgent",
                    control=True,
                )

    def rate_answer(self, db, project, actor, data, resource_id):
        question = self._question(db, project, resource_id)
        if question.status != "done" or question.attempts == 0 or not question.assignee_id:
            fail(409, "not_answered", "Rate a question after it has an answer")
        if actor.id != question.created_by_id and not lead_human(actor):
            fail(403, "not_asker", "Only the asker (or a lead person) rates an answer")
        if question.rating:
            fail(409, "already_rated", "This answer is already rated", rating=question.rating)
        if data.attempt is not None and data.attempt != question.attempts:
            fail(
                409,
                "stale_rating",
                f"You rate answer {data.attempt}, but the question now has answer "
                f"{question.attempts}: read it first",
                current_attempt=question.attempts,
            )
        expert = self.get(db, m.Actor, project.id, question.assignee_id)
        # Not self.insert: its own `model` parameter would clash with the rating's field.
        rating = m.AnswerRating(
            project_id=project.id,
            question_id=question.id,
            expert_id=expert.id,
            rater_id=actor.id,
            attempt=question.attempts,
            verdict=data.verdict,
            reason=data.reason,
            tried=data.tried,
            note=data.note,
            model=question.answer_model,
            contract_version=question.answer_contract_version,
            calibration=question.title.startswith(CALIBRATION_PREFIX),
        )
        db.add(rating)
        db.flush()
        question.rating = data.verdict
        question.version += 1
        follow = f"Уточнення від автора: {data.followup}" if data.followup else ""
        if data.verdict == "helpful":
            expert.expert_strikes = 0
        elif data.verdict == "partial":
            expert.expert_strikes = 0  # "two unhelpful in a row": a partial one breaks it
            if data.followup and tries_left(question):
                self._reoffer(db, project, actor, question, expert.id, follow)
        else:
            expert.expert_strikes += 1
            why = (
                f"Відповідь (спроба {question.attempts}) не допомогла: "
                f"{REASONS.get(data.reason, data.reason)}. Що спробував автор: {data.tried}"
                + (f" {follow}" if follow else "")
            )
            if expert.expert_strikes >= STRIKES_TO_STOP:
                self._stop_expert(db, project, actor, expert, why)
                self._escalate(
                    db,
                    project,
                    actor,
                    question,
                    f"Експерта {expert.name} зупинено: {STRIKES_TO_STOP} незадовільні "
                    f"відповіді поспіль. Остання: {why}",
                )
            elif tries_left(question):
                self._reoffer(db, project, actor, question, expert.id, why)
            else:
                self._escalate(db, project, actor, question, why)
        question._event_extra = {"verdict": data.verdict, "expert_id": expert.id}
        return question

    def _stop_expert(self, db, project, actor, expert, why):
        expert.expert_stopped_at = db.scalar(select(func.clock_timestamp()))
        expert.expert_stop_reason = why[:2000]
        self._notice(
            db,
            project,
            actor,
            expert.id,
            "Тебе зупинено як експерта: дві незадовільні відповіді поспіль. Не бери питань; "
            "чекай через await_work, поки людина змінить модель або контракт і відновить тебе.",
            None,
            "status",
            "urgent",
            control=True,
        )

    def reopen_question(self, db, project, actor, data, resource_id):
        if not lead_human(actor):
            fail(403, "human_required", "A person decides when an escalated question goes back")
        question = self._question(db, project, resource_id)
        if data.expert_id:
            self.get(db, m.Actor, project.id, data.expert_id)
        # A fresh retry budget under the new model or contract; attempt numbers keep going.
        question.escalation, question.rating = "", ""
        question.retry_base = question.attempts
        why = f"Людина повернула питання експертам. {data.note}".strip()
        question.status, question.assignee_id, question.lease_until = "open", None, None
        question.requested_assignee_id = data.expert_id
        if data.note:
            question.description = f"{question.description or question.title}\n\n---\n{why}"
        question.version += 1
        return question

    def close_question(self, db, project, actor, data, resource_id):
        question = self._question(db, project, resource_id)
        if actor.id != question.created_by_id and not lead_human(actor):
            fail(403, "not_asker", "Only the asker (or a lead person) closes a question")
        question.status, question.escalation, question.lease_until = "done", "", None
        question.requested_assignee_id = None
        if data.note:
            question.result = (question.result or "") + f"\n\nЗакрито: {data.note}"
        question.version += 1
        return question

    def resume_expert(self, db, project, actor, data, resource_id):
        if not lead_human(actor):
            fail(403, "human_required", "A person resumes a stopped expert")
        expert = self.get(db, m.Actor, project.id, resource_id)
        expert.expert_strikes, expert.expert_stopped_at, expert.expert_stop_reason = 0, None, ""
        expert.version += 1
        self._notice(
            db,
            project,
            actor,
            expert.id,
            "Тебе відновлено як експерта. Перечитай get_expert_contract (його могли змінити) і "
            f"повертайся до питань. {data.note}".strip(),
            None,
            "status",
            "urgent",
            control=True,
        )
        return {"resource_type": "actors", "actor_id": expert.id, "resumed": True}

    def update_contract(self, db, project, actor, data, resource_id):
        if not lead_human(actor):
            fail(403, "human_required", "Only a person changes the expert contract")
        if data.expected_version != project.expert_contract_version:
            fail(
                409,
                "version_conflict",
                f"The contract is at version {project.expert_contract_version}",
                current_version=project.expert_contract_version,
            )
        project.expert_contract = data.text.strip()
        project.expert_contract_version += 1
        project.expert_contract_at = db.scalar(select(func.clock_timestamp()))
        project.version += 1
        for expert_id in self.active_expert_ids(db, project.id, project.expert_contract_at):
            if expert_id != actor.id:
                self._notice(
                    db,
                    project,
                    actor,
                    expert_id,
                    f"Контракт експерта змінено (версія {project.expert_contract_version}): "
                    "перечитай get_expert_contract перед наступною відповіддю.",
                    None,
                    "status",
                    "urgent",
                    control=True,
                )
        return {"resource_type": "projects", **contract.summary(project)}

    # ----- reading ----------------------------------------------------------------------
    def expert_contract(self, project_id, token):
        with self.context(project_id, token) as (db, project, actor):
            return {"text": contract.text(project), **contract.summary(project)}

    def experts_overview(self, project_id, token):
        """Contract, usefulness by model and contract version, stopped experts and the
        questions that wait for a person."""
        with self.context(project_id, token) as (db, project, actor):
            names = dict(
                db.execute(
                    select(m.Actor.id, m.Actor.name).where(m.Actor.project_id == project.id)
                ).all()
            )
            ratings = list(
                db.scalars(
                    select(m.AnswerRating)
                    .where(m.AnswerRating.project_id == project.id)
                    .order_by(m.AnswerRating.created_at)
                )
            )
            groups = defaultdict(lambda: {"answers": 0, "reasons": defaultdict(int)})
            for rating in ratings:
                key = (rating.model or "невідома модель", rating.contract_version)
                row = groups[key]
                row["answers"] += 1
                row[rating.verdict] = row.get(rating.verdict, 0) + 1
                if rating.reason:
                    row["reasons"][rating.reason] += 1
                row.setdefault("experts", set()).add(names.get(rating.expert_id))
            stats = [
                {
                    "model": model,
                    "contract_version": version,
                    "answers": row["answers"],
                    "helpful": row.get("helpful", 0),
                    "partial": row.get("partial", 0),
                    "unhelpful": row.get("unhelpful", 0),
                    "useful_share": round(
                        (row.get("helpful", 0) + 0.5 * row.get("partial", 0)) / row["answers"], 2
                    ),
                    "reasons": dict(row["reasons"]),
                    "experts": sorted(filter(None, row.get("experts", set()))),
                }
                for (model, version), row in sorted(groups.items(), key=lambda kv: str(kv[0]))
            ]
            stopped = [
                {
                    "id": a.id,
                    "name": a.name,
                    "at": a.expert_stopped_at.isoformat(),
                    "reason": a.expert_stop_reason,
                }
                for a in db.scalars(
                    select(m.Actor).where(
                        m.Actor.project_id == project.id, m.Actor.expert_stopped_at.is_not(None)
                    )
                )
            ]
            by_question = defaultdict(list)
            for rating in ratings:
                by_question[rating.question_id].append(
                    {
                        **{k: v for k, v in record(rating).items() if k != "project_id"},
                        "expert": names.get(rating.expert_id),
                        "rater": names.get(rating.rater_id),
                    }
                )
            escalated = [
                {
                    **{
                        k: getattr(q, k)
                        for k in ("id", "title", "description", "result", "version")
                    },
                    "asker": names.get(q.created_by_id),
                    "ratings": by_question.get(q.id, []),
                }
                for q in db.scalars(
                    select(m.Task).where(
                        m.Task.project_id == project.id,
                        m.Task.kind == "question",
                        m.Task.escalation == "human",
                    )
                )
            ]
            unrated = db.scalar(
                select(func.count()).where(
                    m.Task.project_id == project.id,
                    m.Task.kind == "question",
                    m.Task.status == "done",
                    m.Task.attempts > 0,
                    m.Task.rating == "",
                )
            )
            recent = [
                {**item, "question_id": qid} for qid, items in by_question.items() for item in items
            ]
            recent.sort(key=lambda item: item["created_at"], reverse=True)
            return {
                "contract": contract.summary(project),
                "stats": stats,
                "stopped": stopped,
                "escalated": escalated,
                "unrated": unrated,
                "recent": recent[:20],
                "calibration": contract.CALIBRATION,
                "calibration_prefix": CALIBRATION_PREFIX,
            }

    def answers_to_rate(self, db, project, actor):
        return [
            {"id": q.id, "title": q.title, "version": q.version}
            for q in db.scalars(
                select(m.Task)
                .where(
                    m.Task.project_id == project.id,
                    m.Task.kind == "question",
                    m.Task.created_by_id == actor.id,
                    m.Task.status == "done",
                    m.Task.attempts > 0,
                    m.Task.rating == "",
                    m.Task.assignee_id != actor.id,
                )
                .order_by(m.Task.created_at)
                .limit(5)
            )
        ]
