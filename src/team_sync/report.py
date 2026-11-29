"""The run report (what happened, in numbers) and a handoff draft for a paused agent.

The report replaces collecting feedback by hand after every machine: duplicates the
platform prevented, time to each flag, silences, expert usefulness, platform problems."""

from collections import Counter, defaultdict

from sqlalchemy import func, select

from team_sync import models as m

GAP_MINUTES = 10


def minutes(delta):
    return round(delta.total_seconds() / 60, 1)


class ReportOperations:
    def run_report(self, project_id, token):
        with self.context(project_id, token) as (db, project, actor):
            return build_report(db, project)

    def handoff_draft(self, project_id, token):
        with self.context(project_id, token) as (db, project, actor):
            return {"markdown": handoff(db, project, actor), "name": actor.name}


def build_report(db, project):
    actors = {a.id: a for a in db.scalars(select(m.Actor).where(m.Actor.project_id == project.id))}

    def name(actor_id):
        return actors[actor_id].name if actor_id in actors else None

    events = list(
        db.scalars(select(m.Event).where(m.Event.project_id == project.id).order_by(m.Event.seq))
    )
    agent_events = [
        e for e in events if e.actor_id in actors and actors[e.actor_id].kind == "agent"
    ]
    started = agent_events[0].created_at if agent_events else project.created_at
    finished = events[-1].created_at if events else project.created_at

    # Flags: time from the first agent action to each confirmed flag.
    challenges = {
        c.id: c.title
        for c in db.scalars(select(m.Challenge).where(m.Challenge.project_id == project.id))
    }
    flags = []
    for flag in db.scalars(
        select(m.Flag)
        .where(m.Flag.project_id == project.id, m.Flag.verification_status == "confirmed")
        .order_by(m.Flag.created_at)
    ):
        flags.append(
            {
                "challenge": challenges.get(flag.challenge_id),
                "by": name(flag.author_id),
                "minutes_from_start": minutes(flag.created_at - started),
            }
        )

    # Per agent: actions, findings, longest gap between actions, silences.
    per_agent = defaultdict(lambda: {"actions": 0, "findings": 0, "claims": 0, "collisions": 0})
    last_at, longest = {}, defaultdict(float)
    for event in agent_events:
        row = per_agent[event.actor_id]
        if event.type not in {"activity.report", "message.ack", "collision"}:
            row["actions"] += 1
        if event.type == "finding.create":
            row["findings"] += 1
        if event.type == "claim.acquire":
            row["claims"] += 1
        if event.type == "collision":
            row["collisions"] += 1
        if event.actor_id in last_at:
            gap = minutes(event.created_at - last_at[event.actor_id])
            longest[event.actor_id] = max(longest[event.actor_id], gap)
        last_at[event.actor_id] = event.created_at
    types = Counter(e.type for e in events)
    agents = [
        {
            "name": name(actor_id),
            **row,
            "longest_gap_minutes": longest.get(actor_id, 0),
            "silent": sum(1 for e in events if e.type == "actor.silent" and e.actor_id == actor_id),
            "released": sum(
                1 for e in events if e.type == "actor.released" and e.actor_id == actor_id
            ),
        }
        for actor_id, row in per_agent.items()
    ]
    agents.sort(key=lambda row: -row["actions"])
    collisions = Counter(
        (e.payload or {}).get("code", "?") for e in events if e.type == "collision"
    )

    # Experts: questions, time to answer, verdicts by model.
    questions = list(
        db.scalars(select(m.Task).where(m.Task.project_id == project.id, m.Task.kind == "question"))
    )
    answered_at = {}
    for event in events:
        if event.type == "question.answer":
            resource = (event.payload or {}).get("resource_id")
            answered_at.setdefault(resource, event.created_at)
    waits = [minutes(answered_at[q.id] - q.created_at) for q in questions if q.id in answered_at]
    verdicts = Counter(
        db.scalars(select(m.AnswerRating.verdict).where(m.AnswerRating.project_id == project.id))
    )
    by_model = defaultdict(Counter)
    for model, verdict in db.execute(
        select(m.AnswerRating.model, m.AnswerRating.verdict).where(
            m.AnswerRating.project_id == project.id
        )
    ):
        by_model[model or "невідома модель"][verdict] += 1

    problems = list(
        db.scalars(
            select(m.Problem)
            .where(m.Problem.project_id == project.id)
            .order_by(m.Problem.count.desc())
            .limit(10)
        )
    )
    problem_kinds = dict(
        db.execute(
            select(m.Problem.kind, func.sum(m.Problem.count))
            .where(m.Problem.project_id == project.id)
            .group_by(m.Problem.kind)
        ).all()
    )
    report = {
        "project": project.name,
        "started_at": started.isoformat(),
        "last_event_at": finished.isoformat(),
        "duration_minutes": minutes(finished - started),
        "flags": flags,
        "agents": agents,
        "prevented_duplicates": dict(collisions),
        "claims_taken": types.get("claim.acquire", 0),
        "claims_lapsed": types.get("claim.expired", 0),
        "pauses": types.get("notice.post", 0),
        "silences": types.get("actor.silent", 0),
        "auto_releases": types.get("actor.released", 0),
        "findings": types.get("finding.create", 0),
        "experts": {
            "questions": len(questions),
            "answered": len(answered_at),
            "median_wait_minutes": sorted(waits)[len(waits) // 2] if waits else None,
            "verdicts": dict(verdicts),
            "by_model": {model: dict(counts) for model, counts in by_model.items()},
            "escalated": sum(1 for q in questions if q.escalation),
        },
        "problems": {
            "by_kind": {kind: int(total) for kind, total in problem_kinds.items()},
            "top": [
                {"summary": p.summary, "kind": p.kind, "count": p.count, "status": p.status}
                for p in problems
            ],
        },
    }
    report["markdown"] = markdown(report)
    return report


def markdown(report):
    lines = [
        f"# Звіт: {report['project']}",
        "",
        f"Тривалість: {report['duration_minutes']} хв від першої дії агента.",
        "",
        "## Флаги",
    ]
    lines += [
        f"- {f['challenge'] or '?'}: {f['minutes_from_start']} хв" for f in report["flags"]
    ] or ["- немає підтверджених"]
    lines += [
        "",
        "## Агенти",
        "",
        "| Агент | Дій | Знахідок | Напрямків | Зіткнень | Найдовша пауза, хв | Мовчав |",
        "|---|---|---|---|---|---|---|",
    ]
    lines += [
        f"| {a['name']} | {a['actions']} | {a['findings']} | {a['claims']} | {a['collisions']} "
        f"| {a['longest_gap_minutes']} | {a['silent']} |"
        for a in report["agents"]
    ]
    prevented = report["prevented_duplicates"]
    lines += [
        "",
        "## Координація",
        f"- Попереджено дублів: {sum(prevented.values())}"
        + (f" ({', '.join(f'{k} ×{v}' for k, v in prevented.items())})" if prevented else ""),
        f"- Напрямків узято: {report['claims_taken']}, спливло без звільнення: "
        f"{report['claims_lapsed']}",
        f"- Пауз: {report['pauses']}, мовчань: {report['silences']}, автозвільнень: "
        f"{report['auto_releases']}",
    ]
    experts = report["experts"]
    lines += [
        "",
        "## Експерт",
        f"- Питань: {experts['questions']}, з відповіддю: {experts['answered']}, медіана "
        f"очікування: {experts['median_wait_minutes']} хв, ескальовано: {experts['escalated']}",
        f"- Оцінки: {experts['verdicts'] or 'немає'}",
    ]
    lines += [f"- {model}: {counts}" for model, counts in experts["by_model"].items()]
    problems = report["problems"]
    lines += ["", "## Проблеми платформи", f"- За типом: {problems['by_kind'] or 'немає'}"]
    lines += [f"- ×{p['count']} {p['summary']} ({p['status']})" for p in problems["top"]]
    return "\n".join(lines) + "\n"


def handoff(db, project, actor):
    """A draft of notes/handoff/<callsign>.md from what the platform knows about the agent."""
    now = db.scalar(select(func.clock_timestamp()))
    claims = list(
        db.scalars(
            select(m.Claim).where(
                m.Claim.project_id == project.id,
                m.Claim.holder_id == actor.id,
                m.Claim.released_at.is_(None),
                m.Claim.expires_at > now,
            )
        )
    )
    tasks = list(
        db.scalars(
            select(m.Task).where(
                m.Task.project_id == project.id,
                m.Task.assignee_id == actor.id,
                m.Task.status == "running",
            )
        )
    )
    findings = list(
        db.scalars(
            select(m.Finding)
            .where(m.Finding.project_id == project.id, m.Finding.author_id == actor.id)
            .order_by(m.Finding.created_at.desc())
            .limit(8)
        )
    )
    logs = list(
        db.scalars(
            select(m.Log)
            .where(m.Log.project_id == project.id, m.Log.author_id == actor.id)
            .order_by(m.Log.created_at.desc())
            .limit(5)
        )
    )
    lines = [
        f"# Handoff: {actor.name}",
        "",
        f"Чернетка від платформи ({now.isoformat()}). Доповни розділи з «TODO» і збережи як "
        f"notes/handoff/{actor.name}.md (або знахідкою), потім звільни напрямки.",
        "",
        "## Що тримаю",
    ]
    lines += [f"- напрямок «{c.name}»" + (f": {c.note}" if c.note else "") for c in claims]
    lines += [f"- робота «{t.title}» ({t.id})" for t in tasks]
    if not claims and not tasks:
        lines.append("- нічого")
    lines += ["", "## Останні знахідки"]
    lines += [f"- [{f.kind}] {f.title} ({f.id})" for f in findings] or ["- немає"]
    lines += ["", "## Останні записи журналу"]
    lines += [f"- {log.body[:200]}" for log in logs] or ["- немає"]
    lines += [
        "",
        "## Стан зараз (TODO)",
        "- що саме запущено або напівзроблено, де результати;",
        "",
        "## Наступний крок (TODO)",
        "- з чого почати тому, хто продовжить, і чого НЕ повторювати;",
    ]
    return "\n".join(lines) + "\n"
