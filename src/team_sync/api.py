import asyncio
import base64
import contextlib
import hashlib
import json
import logging
import os
import re
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Header, Query, Request
from fastapi.responses import (
    FileResponse,
    JSONResponse,
    PlainTextResponse,
    Response,
    StreamingResponse,
)
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from team_sync import repo as git
from team_sync import roles
from team_sync import schemas as s
from team_sync.core import WRITE_ROLES, Core, DomainError
from team_sync.settings import Settings

security = HTTPBearer(auto_error=False)
BROWSER_COOKIE = "team_sync_access"
Collection = Literal[
    "actors",
    "challenges",
    "tasks",
    "findings",
    "flags",
    "verifications",
    "submissions",
    "artifacts",
    "activities",
    "logs",
    "links",
    "hint_requests",
    "runners",
    "runs",
]


def credential(
    request: Request, auth: Annotated[HTTPAuthorizationCredentials | None, Depends(security)]
):
    if request.headers.get("Authorization"):
        if auth is None:
            raise DomainError(401, "invalid_credential", "Bearer credential required")
        return auth.credentials
    actor_id = request.headers.get("X-Team-Sync-Actor")
    cookie_name = f"team_sync_actor_{actor_id}" if actor_id else BROWSER_COOKIE
    token = request.cookies.get(cookie_name) if request.path_params.get("project_id") else None
    if token:
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            if request.headers.get("X-Team-Sync-Browser") != "1" or request.headers.get(
                "Origin"
            ) != str(request.base_url).rstrip("/"):
                raise DomainError(
                    403, "browser_origin_required", "A same-origin browser request is required"
                )
        return token
    raise DomainError(401, "invalid_credential", "Project access is required")


Token = Annotated[str, Depends(credential)]


def git_token(request: Request):
    """Token from HTTP Basic (password) or Bearer, as git clients send it."""
    header = request.headers.get("Authorization", "")
    scheme, _, value = header.partition(" ")
    if scheme.lower() == "bearer" and value:
        return value.strip()
    if scheme.lower() == "basic" and value:
        try:
            decoded = base64.b64decode(value).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            return None
        return decoded.partition(":")[2] or None
    return None


async def sweep_forever(core, every):
    """Silence and lapsed directions are noticed without anyone asking."""
    while True:
        await asyncio.sleep(every)
        try:
            await run_in_threadpool(core.sweep)
        except Exception:  # noqa: BLE001 - the next round tries again
            logging.getLogger("team_sync.pulse").exception("sweep failed")


def create_app(settings: Settings | None = None):
    settings = settings or Settings.from_env()
    if not settings.bootstrap_token or len(settings.bootstrap_token) < 16:
        raise ValueError("TEAM_SYNC_BOOTSTRAP_TOKEN must contain at least 16 characters")
    core = Core(settings)

    @asynccontextmanager
    async def lifespan(app):
        settings.artifact_dir.mkdir(parents=True, exist_ok=True)
        sweeper = (
            asyncio.create_task(sweep_forever(core, settings.sweep_seconds))
            if settings.sweep_seconds > 0
            else None
        )
        yield
        if sweeper:
            sweeper.cancel()
        core.engine.dispose()

    app = FastAPI(title="CTF Team Sync", version="0.9.0", lifespan=lifespan)
    app.state.core = core

    @app.middleware("http")
    async def browser_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        elif request.url.path not in {"/docs", "/redoc", "/openapi.json", "/health"}:
            response.headers["Cache-Control"] = "no-cache"
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; script-src 'self'; style-src 'self'; "
                "connect-src 'self'; img-src 'self' data: blob:; object-src 'none'; "
                "base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
            )
        return response

    @app.exception_handler(DomainError)
    async def domain_error(request, exc):
        return JSONResponse(
            status_code=exc.status,
            content={"code": exc.code, "detail": exc.detail, **exc.extra},
            headers=(
                {"WWW-Authenticate": "Bearer"}
                if exc.status == 401
                else {"Retry-After": "60"}
                if exc.status == 429
                else None
            ),
        )

    @app.exception_handler(ValidationError)
    async def validation_error(request, exc):
        return JSONResponse(
            status_code=422,
            content={
                "code": "validation_error",
                "detail": json.loads(exc.json(include_input=False)),
            },
        )

    @app.get("/health")
    def health():
        # "service" lets clients tell this server apart from another app on the same port.
        return {"status": "ok", "service": "ctf-team-sync", "version": app.version}

    @app.post("/api/v1/join", status_code=201)
    def join(data: s.JoinRequest, token: Token):
        """Redeem an invite: creates the teammate (human) and their first agent."""
        return core.join(token, data)

    @app.post("/api/v1/projects/{project_id}/invites", status_code=201)
    def create_invite(project_id: s.ID, data: s.InviteCreate, token: Token):
        return core.create_invite(project_id, token, data)

    @app.get("/api/v1/projects/{project_id}/invites")
    def list_invites(project_id: s.ID, token: Token):
        return {"items": core.invites(project_id, token)}

    @app.post("/api/v1/projects/{project_id}/invites/{invite_id}/revoke")
    def revoke_invite(project_id: s.ID, invite_id: s.ID, token: Token):
        return core.revoke_invite(project_id, token, invite_id)

    @app.get("/api/v1/projects/{project_id}/participants")
    def task_participants(
        project_id: s.ID,
        token: Token,
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=500)] = 500,
    ):
        return {"items": core.participant_rows(project_id, token, offset, limit)}

    @app.get("/api/v1/projects/{project_id}/challenges/{challenge_id}/dossier")
    def dossier(project_id: s.ID, challenge_id: s.ID, token: Token):
        """Complete challenge documentation: Markdown writeup/history plus graph JSON."""
        return core.dossier(project_id, token, challenge_id)

    @app.get(
        "/api/v1/projects/{project_id}/challenges/{challenge_id}/dossier.md",
        response_class=PlainTextResponse,
    )
    def dossier_markdown(project_id: s.ID, challenge_id: s.ID, token: Token):
        return PlainTextResponse(
            core.dossier(project_id, token, challenge_id)["markdown"],
            media_type="text/markdown; charset=utf-8",
        )

    @app.get("/api/v1/projects/{project_id}/stalled")
    def stalled(project_id: s.ID, token: Token, minutes: Annotated[int, Query(ge=1, le=1440)] = 20):
        """Running tasks without findings/logs for `minutes`, or with a blocked assignee."""
        return core.stalled(project_id, token, minutes)

    @app.get("/api/v1/roles")
    def role_catalog():
        """Agent roles; get the full instructions from /api/v1/roles/{role}."""
        return roles.catalog()

    @app.get("/api/v1/roles/{role}")
    def role_instructions(role: Literal["worker", "expert", "coordinator"], once: bool = False):
        return {"role": role, "instructions": roles.instructions(role, once)}

    @app.get("/api/v1/projects/{project_id}/prompts")
    def project_prompts(project_id: s.ID, token: Token):
        """Short prompts to paste into an agent, filled in for this project."""
        me = core.whoami(project_id, token)
        human = me.get("owner_name") or me["actor"]["name"]
        return roles.prompts(me["project"]["name"], human)

    @app.get("/api/v1/projects/{project_id}/board")
    def board(project_id: s.ID, token: Token):
        """The whole team state in one bounded response (coordinators, dashboards)."""
        return core.board(project_id, token)

    @app.post("/api/v1/projects/{project_id}/runners")
    def register_runner(project_id: s.ID, data: s.RunnerRegister, token: Token):
        """Runner heartbeat. Returns its approved/cancelled runs and open questions."""
        return core.register_runner(project_id, token, data)

    @app.post("/api/v1/projects/{project_id}/runs/{run_id}/state")
    def run_state(project_id: s.ID, run_id: s.ID, data: s.RunState, token: Token):
        return core.update_run_state(project_id, token, run_id, data)

    @app.get("/api/v1/projects/{project_id}/me")
    def me(project_id: s.ID, token: Token):
        return core.whoami(project_id, token)

    @app.get("/api/v1/projects/{project_id}/ctf.md", response_class=PlainTextResponse)
    def ctf_markdown(project_id: s.ID, token: Token):
        return PlainTextResponse(
            core.briefing(project_id, token), media_type="text/markdown; charset=utf-8"
        )

    @app.get("/api/v1/projects/{project_id}/briefing")
    def briefing(project_id: s.ID, token: Token):
        return {"format": "markdown", "name": "CTF.md", "text": core.briefing(project_id, token)}

    @app.post("/api/v1/projects", status_code=201)
    def initialize(data: s.ProjectCreate, token: Token):
        return core.initialize(token, data)

    @app.post("/api/v1/projects/{project_id}/actors", status_code=201)
    def enroll(project_id: s.ID, data: s.ActorCreate, token: Token):
        return core.enroll(project_id, token, data)

    @app.post("/api/v1/projects/{project_id}/actors/{actor_id}/revoke")
    def revoke(project_id: s.ID, actor_id: s.ID, token: Token):
        return core.revoke(project_id, token, actor_id)

    @app.get("/api/v1/projects/{project_id}/snapshot")
    def snapshot(project_id: s.ID, token: Token):
        return core.snapshot(project_id, token)

    @app.post("/api/v1/projects/{project_id}/browser-session")
    def browser_session(project_id: s.ID, token: Token, request: Request):
        with core.context(project_id, token) as (_, __, actor):
            result = {"project_id": project_id, "actor_id": actor.id}
        response = JSONResponse(result)
        response.set_cookie(
            BROWSER_COOKIE,
            token,
            max_age=7 * 24 * 3600,
            path=f"/api/v1/projects/{project_id}/",
            httponly=True,
            secure=request.url.scheme == "https",
            samesite="strict",
        )
        response.set_cookie(
            f"team_sync_actor_{result['actor_id']}",
            token,
            max_age=7 * 24 * 3600,
            path=f"/api/v1/projects/{project_id}/",
            httponly=True,
            secure=request.url.scheme == "https",
            samesite="strict",
        )
        return response

    @app.delete("/api/v1/projects/{project_id}/browser-session")
    def forget_browser_session(project_id: s.ID, token: Token, request: Request):
        response = JSONResponse({"disconnected": True})
        names = [
            name
            for name, value in request.cookies.items()
            if value == token and (name == BROWSER_COOKIE or name.startswith("team_sync_actor_"))
        ]
        for name in names:
            response.delete_cookie(
                name, path=f"/api/v1/projects/{project_id}/", httponly=True, samesite="strict"
            )
        return response

    @app.get("/api/v1/projects/{project_id}/agent-context")
    def agent_context(project_id: s.ID, token: Token, query: Annotated[s.WorkspaceQuery, Query()]):
        return core.agent_context(project_id, token, query)

    @app.get("/api/v1/projects/{project_id}/resources/{collection}/{resource_id}")
    def resource(
        project_id: s.ID,
        collection: s.ResourceCollection,
        resource_id: s.ID,
        token: Token,
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=50)] = 10,
    ):
        return core.resource(project_id, token, collection, resource_id, offset, limit)

    @app.get("/api/v1/projects/{project_id}/search")
    def search(project_id: s.ID, token: Token, query: Annotated[s.SearchQuery, Query()]):
        return core.search(project_id, token, query)

    @app.get("/api/v1/projects/{project_id}/collections/{collection}")
    def listing(
        project_id: s.ID,
        collection: Collection,
        token: Token,
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
    ):
        return {"items": core.listing(project_id, token, collection, offset, limit)}

    @app.post("/api/v1/projects/{project_id}/commands")
    def command(project_id: s.ID, data: s.AgentAction, token: Token):
        return core.execute(
            project_id,
            token,
            data.operation,
            data.arguments,
            data.resource_id,
            data.idempotency_key,
        )

    @app.get("/api/v1/projects/{project_id}/inbox")
    def inbox(
        project_id: s.ID,
        token: Token,
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
    ):
        return {"items": core.inbox(project_id, token, offset, limit)}

    @app.get("/api/v1/projects/{project_id}/journal")
    def journal(project_id: s.ID, token: Token, query: Annotated[s.JournalQuery, Query()]):
        return core.journal(project_id, token, query)

    @app.get("/api/v1/projects/{project_id}/resources/{collection}/{resource_id}/history")
    def history(
        project_id: s.ID,
        collection: s.ResourceCollection,
        resource_id: s.ID,
        token: Token,
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=20)] = 5,
        revision_id: s.ID | None = None,
        max_chars: Annotated[int, Query(ge=4000, le=32000)] = 12000,
    ):
        return core.edit_history(
            project_id, token, collection, resource_id, offset, limit, revision_id, max_chars
        )

    @app.get("/api/v1/projects/{project_id}/edit-contracts")
    def edit_contract(project_id: s.ID, token: Token, collection: s.EditableCollection):
        from team_sync.editing import FIELDS

        with core.context(project_id, token):
            return {"collection": collection, "changes": FIELDS[collection].model_json_schema()}

    @app.get("/api/v1/projects/{project_id}/attention")
    def attention(project_id: s.ID, token: Token, query: Annotated[s.AttentionQuery, Query()]):
        return core.attention(project_id, token, query)

    @app.get("/api/v1/projects/{project_id}/outbox")
    def outbox(
        project_id: s.ID,
        token: Token,
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
    ):
        return {"items": core.outbox(project_id, token, offset, limit)}

    @app.get("/api/v1/projects/{project_id}/events")
    def events(
        project_id: s.ID,
        token: Token,
        after: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
    ):
        return core.events(project_id, token, after, limit)

    @app.get("/api/v1/projects/{project_id}/messages/{message_id}")
    def message(project_id: s.ID, message_id: s.ID, token: Token):
        return core.message(project_id, token, message_id)

    async def wait_batch(request, project_id, token, after, timeout):
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            batch = await run_in_threadpool(core.events, project_id, token, after)
            if batch["items"] or asyncio.get_running_loop().time() >= deadline:
                return batch
            if await request.is_disconnected():
                return batch
            await asyncio.sleep(min(0.25, max(0, deadline - asyncio.get_running_loop().time())))

    @app.get("/api/v1/projects/{project_id}/events/wait")
    async def wait_events(
        request: Request,
        project_id: s.ID,
        token: Token,
        after: Annotated[int, Query(ge=0)] = 0,
        timeout: Annotated[int, Query(ge=0, le=25)] = 25,
    ):
        return await wait_batch(request, project_id, token, after, timeout)

    @app.get("/api/v1/projects/{project_id}/events/stream")
    async def stream_events(
        request: Request,
        project_id: s.ID,
        token: Token,
        after: Annotated[int, Query(ge=0)] = 0,
        last_event_id: Annotated[int | None, Header(ge=0)] = None,
    ):
        cursor = last_event_id if last_event_id is not None else after
        # Authenticate and validate the cursor before sending response headers.
        await run_in_threadpool(core.events, project_id, token, cursor, 1)

        async def stream():
            nonlocal cursor
            while not await request.is_disconnected():
                batch = await wait_batch(request, project_id, token, cursor, 10)
                if not batch["items"]:
                    yield ": keepalive\n\n"
                for event in batch["items"]:
                    yield f"id: {event['seq']}\nevent: change\ndata: {json.dumps(event)}\n\n"
                    cursor = event["seq"]

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    @app.post("/api/v1/projects/{project_id}/artifacts", status_code=201)
    async def upload(
        request: Request,
        project_id: s.ID,
        token: Token,
        idempotency_key: Annotated[str, Header(min_length=1, max_length=128)],
        name: Annotated[str, Query(min_length=1, max_length=255, pattern=r"^[^/\\\x00-\x1f]+$")],
        requires_review: bool = False,
        media_type: Annotated[
            str, Query(min_length=1, max_length=120)
        ] = "application/octet-stream",
        supersedes_id: s.ID | None = None,
        expected_version: Annotated[int | None, Query(ge=1)] = None,
    ):
        def authorize():
            with core.context(project_id, token, roles=WRITE_ROLES):
                pass

        await run_in_threadpool(authorize)
        directory = settings.artifact_dir / project_id
        directory.mkdir(parents=True, exist_ok=True)
        file_hash, size = hashlib.sha256(), 0
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as temporary:
            temp_path = Path(temporary.name)
            try:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > settings.max_artifact_bytes:
                        raise DomainError(413, "artifact_too_large", "Artifact exceeds size limit")
                    file_hash.update(chunk)
                    await run_in_threadpool(temporary.write, chunk)
                sha256 = file_hash.hexdigest()
                destination = directory / sha256

                def publish_bytes():
                    temporary.flush()
                    os.fsync(temporary.fileno())
                    try:
                        os.link(temp_path, destination)
                    except FileExistsError:
                        pass
                    # Persist both the blob entry and a newly created project directory.
                    for durable_directory in (directory, settings.artifact_dir):
                        directory_fd = os.open(durable_directory, os.O_RDONLY)
                        try:
                            os.fsync(directory_fd)
                        finally:
                            os.close(directory_fd)

                await run_in_threadpool(publish_bytes)
                return await run_in_threadpool(
                    core.add_artifact,
                    project_id,
                    token,
                    name,
                    sha256,
                    size,
                    idempotency_key,
                    requires_review,
                    media_type,
                    supersedes_id,
                    expected_version,
                )
            finally:
                temp_path.unlink(missing_ok=True)

    @app.get("/api/v1/projects/{project_id}/artifacts/{artifact_id}/content")
    def download(project_id: s.ID, artifact_id: s.ID, token: Token):
        artifact = core.artifact(project_id, token, artifact_id)
        return FileResponse(
            settings.artifact_dir / project_id / artifact["sha256"],
            filename=artifact["name"],
            media_type="application/octet-stream",
            headers={"X-Content-SHA256": artifact["sha256"]},
        )

    # ----- research repository ----------------------------------------------------------
    @app.get("/api/v1/projects/{project_id}/signals")
    def signals(project_id: s.ID, token: Token):
        """Cheap status for frequent checks: unread/urgent, human notice, pause, stop."""
        return core.signals(project_id, token)

    @app.get("/api/v1/projects/{project_id}/report")
    def run_report(project_id: s.ID, token: Token):
        """What happened in this project, in numbers, plus the same as markdown."""
        return core.run_report(project_id, token)

    @app.get("/api/v1/projects/{project_id}/handoff-draft")
    def handoff_draft(project_id: s.ID, token: Token):
        """A draft handoff for the caller from its directions, tasks, findings and logs."""
        return core.handoff_draft(project_id, token)

    @app.get("/api/v1/projects/{project_id}/expert-contract")
    def expert_contract(project_id: s.ID, token: Token):
        """The rules between agents who ask and experts who answer (versioned)."""
        return core.expert_contract(project_id, token)

    @app.get("/api/v1/projects/{project_id}/experts")
    def experts(project_id: s.ID, token: Token):
        """Usefulness by model and contract version, stopped experts, escalated questions."""
        return core.experts_overview(project_id, token)

    @app.get("/api/v1/projects/{project_id}/problems")
    def problems(
        project_id: s.ID,
        token: Token,
        status: Literal["open", "fixed", "ignored", "environment"] | None = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 200,
    ):
        """Problems of the platform (MCP, server, web, instructions), repeats grouped."""
        return core.list_problems(project_id, token, status, limit)

    @app.get("/api/v1/projects/{project_id}/claims")
    def claims(project_id: s.ID, token: Token):
        """Directions currently held by participants (name, holder, expiry)."""
        return core.list_claims(project_id, token)

    @app.get("/api/v1/projects/{project_id}/repo")
    def repo_info(project_id: s.ID, token: Token):
        """Head, your pushable branch, layout and limits of the research repository."""
        return core.repo_info(project_id, token)

    @app.get("/api/v1/projects/{project_id}/repo/tree")
    def repo_tree(project_id: s.ID, token: Token, path: str = "", recursive: bool = False):
        return core.repo_tree(project_id, token, path, recursive)

    @app.get("/api/v1/projects/{project_id}/repo/file")
    def repo_file(project_id: s.ID, token: Token, path: str):
        return core.repo_read(project_id, token, path)

    @app.get("/api/v1/projects/{project_id}/repo/search")
    def repo_search(project_id: s.ID, token: Token, q: str, path: str = ""):
        return core.repo_search(project_id, token, q, path)

    @app.get("/api/v1/projects/{project_id}/repo/history")
    def repo_history(project_id: s.ID, token: Token, path: str = "", limit: int = 30):
        return core.repo_history(project_id, token, path, limit)

    @app.get("/api/v1/projects/{project_id}/repo/records")
    def repo_records(
        project_id: s.ID, token: Token, kind: str | None = None, status: str | None = None
    ):
        """The indexed hypotheses, findings, recon, checks and tools (front-matter)."""
        return core.repo_records(project_id, token, kind, status)

    @app.post("/api/v1/projects/{project_id}/repo/commit")
    def repo_commit(project_id: s.ID, data: s.RepoWrite, token: Token):
        return core.repo_write(project_id, token, data)

    @app.post("/api/v1/projects/{project_id}/repo/validate")
    def repo_validate(project_id: s.ID, data: s.RepoWrite, token: Token):
        """Check files against the repository rules without writing them."""
        return core.repo_validate(project_id, token, data)

    @app.get("/api/v1/projects/{project_id}/repo/tools")
    def repo_tools(project_id: s.ID, token: Token):
        return core.repo_tools(project_id, token)

    @app.post("/api/v1/projects/{project_id}/repo/tools/{name}/decision")
    def repo_tool_decision(project_id: s.ID, name: str, data: s.ToolDecision, token: Token):
        return core.repo_decide_tool(project_id, token, name, data)

    @app.post("/api/v1/projects/{project_id}/repo/reindex")
    def repo_reindex(project_id: s.ID, token: Token):
        return core.repo_reindex(project_id, token)

    @app.api_route(
        "/git/{project_id}.git/{rest:path}", methods=["GET", "POST"], include_in_schema=False
    )
    async def git_http(project_id: str, rest: str, request: Request):
        """Smart HTTP for git clone/fetch/push. Username: anything; password: your token."""
        challenge = {"WWW-Authenticate": 'Basic realm="team-sync"'}
        token = git_token(request)
        if token is None:
            return PlainTextResponse("Credentials required", 401, headers=challenge)
        if not re.fullmatch(
            r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", project_id
        ):
            return PlainTextResponse("Not found", 404)
        pushing = rest.endswith("git-receive-pack") or "git-receive-pack" in request.url.query
        try:
            repo, actor = await run_in_threadpool(
                core.repo_session, project_id, token, write=pushing
            )
        except DomainError as error:
            code = 401 if error.status == 401 else error.status
            return PlainTextResponse(error.detail, code, headers=challenge if code == 401 else None)
        body = await request.body() if request.method == "POST" else b""
        if len(body) > git.MAX_PUSH_BYTES:
            return PlainTextResponse("Push is too large", 413)
        branch = git.slug_branch(actor["name"], actor["id"])
        status, headers, chunks = await run_in_threadpool(
            git.http_backend,
            repo,
            request.method,
            rest,
            request.url.query,
            request.headers.get("content-type"),
            request.headers.get("content-encoding"),
            body,
            actor,
            branch,
        )
        if rest.endswith("git-receive-pack") and request.method == "POST":
            payload = b"".join(await run_in_threadpool(list, chunks))
            with contextlib.suppress(DomainError):
                await run_in_threadpool(core.repo_sync, project_id, token)
            return Response(payload, status, headers)
        return StreamingResponse(chunks, status, headers)

    app.mount("/", StaticFiles(directory=Path(__file__).with_name("web"), html=True), name="web")
    return app
