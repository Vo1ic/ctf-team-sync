"""Research repository: access control, database index and tool decisions around repo.py."""

import json

from sqlalchemy import func, select

from team_sync import models as m
from team_sync import repo as git
from team_sync import repo_rules as rules
from team_sync import schemas as s
from team_sync.domain import fail, record

LEAD_ROLES = {"owner", "coordinator"}
WRITE_ROLES = {"owner", "coordinator", "worker"}


def as_http_error(call):
    """Translate git-layer errors into the API's error shape."""

    def wrapper(*args, **kwargs):
        try:
            return call(*args, **kwargs)
        except rules.RuleError as error:
            fail(422, error.code, error.message, path=error.path)
        except git.RepoError as error:
            fail(error.status, error.code, error.message, **error.extra)

    wrapper.__name__ = call.__name__
    return wrapper


class RepoOperations:
    def repo_path(self, project_id):
        return self.settings.repo_dir / project_id[:2] / f"{project_id}.git"

    @staticmethod
    def repo_enabled(project):
        return project.profile == "research" or bool((project.capabilities or {}).get("repo"))

    def open_repo(self, project):
        if not self.repo_enabled(project):
            fail(
                409,
                "repo_disabled",
                "This project has no research repository (create it with profile research)",
            )
        repo = git.GitRepo(self.repo_path(project.id))
        if not repo.ready():
            with git.init_lock(self.settings.repo_dir):
                repo.init()
        repo.ensure_config()
        return repo

    def repo_session(self, project_id, token, *, write=False):
        """Authorize and return (repo, actor snapshot) without holding a DB transaction."""
        roles = WRITE_ROLES if write else None
        with self.context(project_id, token, roles=roles) as (db, project, actor):
            repo = self.open_repo(project)
            owner = self.get(db, m.Actor, project_id, actor.owner_id) if actor.owner_id else None
            return repo, {
                "id": actor.id,
                "name": actor.name,
                "role": actor.role,
                "kind": actor.kind,
                # Git identity: the person the agent works for, and the agent as the address.
                "git_name": owner.name if owner else actor.name,
                "git_email": git.git_email(actor.name),
            }

    # ----- index ---------------------------------------------------------------------
    def repo_sync(self, project_id, token):
        """Bring the record index and the event stream up to date with main."""
        with self.context(project_id, token, write=True) as (db, project, actor):
            repo = self.open_repo(project)
            head = repo.head()
            state = db.get(m.RepoState, project_id)
            old = state.head if state else None
            if old == head:
                return {"head": head, "changed": 0}
            try:
                rows = repo.changes(old, head)
            except git.RepoError:
                rows, old = repo.changes(None, head), None
                for item in db.scalars(
                    select(m.RepoRecord).where(m.RepoRecord.project_id == project_id)
                ):
                    db.delete(item)
            existing = {
                item.path: item
                for item in db.scalars(
                    select(m.RepoRecord).where(m.RepoRecord.project_id == project_id)
                )
            }
            by_name = {
                git.git_local(item.name).casefold(): item.id
                for item in db.scalars(select(m.Actor).where(m.Actor.project_id == project_id))
            }
            try:
                latest = repo.authors(old, head)
            except git.RepoError:
                latest = {}
            upserts = [(path, sha) for status, path, _, sha in rows if status != "D"]
            blobs = repo.blobs([sha for _, sha in upserts]) if upserts else {}
            for status, path, _, _ in rows:
                if status == "D" and path in existing:
                    db.delete(existing.pop(path))
            for path, sha in upserts:
                try:
                    parsed = rules.check_file(path, blobs[sha])
                except rules.RuleError:
                    parsed = rules.Record(path)
                item = existing.get(path) or m.RepoRecord(project_id=project_id, path=path)
                item.kind, item.record_id, item.title = parsed.kind, parsed.record_id, parsed.title
                item.status, item.severity = parsed.status, parsed.severity
                item.based_on, item.refutes = parsed.based_on, parsed.refutes
                email = latest.get(path, "")
                item.author_id = by_name.get(email.split("@")[0].casefold(), actor.id)
                item.commit = head
                db.add(item)
            if state is None:
                db.add(m.RepoState(project_id=project_id, head=head))
            else:
                state.head = head
            self.emit(
                db,
                project,
                actor,
                "repo.commit",
                {
                    "resource_id": head,
                    "paths": [path for _, path, _, _ in rows][:20],
                    "count": len(rows),
                },
            )
            return {"head": head, "changed": len(rows)}

    # ----- reading -------------------------------------------------------------------
    @as_http_error
    def repo_info(self, project_id, token):
        repo, actor = self.repo_session(project_id, token)
        return {
            "head": repo.head(),
            "branch": git.slug_branch(actor["name"], actor["id"]),
            "git_identity": {
                "name": actor["git_name"],
                "email": actor["git_email"],
                "setup": f"git config user.name '{actor['git_name']}' && "
                f"git config user.email '{actor['git_email']}'",
            },
            "git_path": f"/git/{project_id}.git",
            **rules.schema_summary(),
            "layout": {"files": sorted(rules.TOP_FILES), "folders": sorted(rules.TOP_DIRS)},
            "limits": {
                "file_bytes": rules.MAX_FILE_BYTES,
                "change_files": rules.MAX_CHANGE_FILES,
                "change_bytes": rules.MAX_CHANGE_BYTES,
            },
            "how": "repo_write for small edits; or git clone, commit and push your branch: "
            "it is promoted to main automatically after the rules pass.",
        }

    @as_http_error
    def repo_tree(self, project_id, token, path="", recursive=False):
        repo, _ = self.repo_session(project_id, token)
        return {"head": repo.head(), "items": repo.tree(path, recursive=recursive)}

    @as_http_error
    def repo_read(self, project_id, token, path):
        repo, _ = self.repo_session(project_id, token)
        found = repo.read(path)
        if found is None:
            fail(404, "not_found", f"{path} does not exist on main")
        found["content"] = found["content"].decode("utf-8", "replace")
        # `blob` is the file's version (pass it as expected_blob); `main_commit` is the repo head.
        found["main_commit"] = found["head"] = repo.head()  # `head` kept for older clients
        return found

    @as_http_error
    def repo_search(self, project_id, token, query, path=""):
        repo, _ = self.repo_session(project_id, token)
        return {"hits": repo.search(query, path), "head": repo.head()}

    @as_http_error
    def repo_history(self, project_id, token, path="", limit=30):
        repo, _ = self.repo_session(project_id, token)
        return {"items": repo.history(path, limit)}

    def repo_records(self, project_id, token, kind=None, status=None):
        with self.context(project_id, token) as (db, project, _):
            self.open_repo(project)
            query = select(m.RepoRecord).where(m.RepoRecord.project_id == project_id)
            if kind:
                query = query.where(m.RepoRecord.kind == kind)
            else:  # the README stubs of every folder are not records
                query = query.where(m.RepoRecord.kind != "document")
            if status:
                query = query.where(m.RepoRecord.status == status)
            rows = list(db.scalars(query.order_by(m.RepoRecord.path).limit(500)))
            from team_sync.claims import active_claims

            now = db.scalar(select(func.clock_timestamp()))
            held = {c["name"].casefold(): c for c in active_claims(db, project_id, now)}
            items = []
            for row in rows:
                item = record(row)
                claim = (
                    held.get(f"hypothesis:{row.record_id}".casefold())
                    if row.kind == "hypothesis"
                    else None
                )
                if claim:
                    item["claimed_by"] = claim["holder"]
                    item["claim_expires_in_seconds"] = claim["expires_in_seconds"]
                items.append(item)
            return {"items": items}

    # ----- writing -------------------------------------------------------------------
    @as_http_error
    def repo_write(self, project_id, token, data: s.RepoWrite):
        repo, actor = self.repo_session(project_id, token, write=True)
        files, expected = {}, {}
        for change in data.changes:
            if change.path in files:
                fail(422, "duplicate_path", f"{change.path} appears twice")
            files[change.path] = None if change.delete else change.content.encode("utf-8")
            if change.expected_blob is not None:
                expected[change.path] = change.expected_blob
        done = repo.commit(
            files, actor["git_name"], actor["git_email"], data.message, expected=expected
        )
        synced = self.repo_sync(project_id, token)
        return {
            "commit": done["commit"],
            "changed": done["changed"],
            "records": [
                {"path": r.path, "kind": r.kind, "id": r.record_id} for r in done["records"]
            ],
            "head": synced["head"],
        }

    @as_http_error
    def repo_validate(self, project_id, token, data: s.RepoWrite):
        """Dry run: the same rules a commit or push must pass, without writing anything."""
        self.repo_session(project_id, token, write=True)
        upserts = {c.path: c.content.encode("utf-8") for c in data.changes if not c.delete}
        rules.check_deleted([c.path for c in data.changes if c.delete])
        records = rules.check_change(upserts)
        return {
            "ok": True,
            "records": [{"path": r.path, "kind": r.kind, "id": r.record_id} for r in records],
        }

    # ----- shared tools ----------------------------------------------------------------
    def tool_state(self, row, tree):
        if row is None:
            return "unverified"
        if row.tree == tree:
            return row.status
        return "changed_since_decision"

    @as_http_error
    def repo_tools(self, project_id, token):
        repo, _ = self.repo_session(project_id, token)
        with self.context(project_id, token) as (db, project, _):
            rows = {
                row.name: row
                for row in db.scalars(select(m.RepoTool).where(m.RepoTool.project_id == project_id))
            }
        items = []
        for entry in repo.tree("tools"):
            if entry["type"] != "tree":
                continue
            name = entry["path"].split("/", 1)[1]
            manifest = repo.read(f"tools/{name}/manifest.json")
            try:
                info = json.loads(manifest["content"]) if manifest else {}
            except ValueError:
                info = {}
            row = rows.get(name)
            items.append(
                {
                    "name": name,
                    "purpose": info.get("purpose", ""),
                    "entry": info.get("entry", ""),
                    "language": info.get("language", ""),
                    "args": info.get("args", []),
                    "tree": entry["id"],
                    "status": self.tool_state(row, entry["id"]),
                    "decided_by_id": row.decided_by_id if row else None,
                    "note": row.note if row else "",
                    "run_automatically": self.tool_state(row, entry["id"]) == "verified",
                }
            )
        return {"items": items, "head": repo.head()}

    @as_http_error
    def repo_decide_tool(self, project_id, token, name, data: s.ToolDecision):
        with self.context(project_id, token, write=True, roles=LEAD_ROLES) as (db, project, actor):
            if actor.kind != "human":
                fail(403, "human_required", "Only a person may verify or reject a shared tool")
            repo = self.open_repo(project)
            tree = repo.tool_tree(name)
            if tree is None:
                fail(404, "not_found", f"tools/{name} does not exist on main")
            manifest = repo.read(f"tools/{name}/manifest.json")
            try:
                info = json.loads(manifest["content"]) if manifest else None
            except ValueError:
                info = None
            if not info or not repo.entry(f"tools/{name}/{info.get('entry', '')}"):
                fail(422, "bad_manifest", "The manifest entry file must exist in the tool folder")
            row = db.scalar(
                select(m.RepoTool).where(
                    m.RepoTool.project_id == project.id, m.RepoTool.name == name
                )
            ) or m.RepoTool(project_id=project.id, name=name)
            row.tree, row.status, row.note = tree, data.decision, data.note
            row.decided_by_id = actor.id
            db.add(row)
            db.flush()
            self.emit(
                db,
                project,
                actor,
                "repo.tool_decision",
                {"resource_id": row.id, "tool": name, "decision": data.decision, "tree": tree},
            )
            return {"name": name, "tree": tree, "status": data.decision}

    @as_http_error
    def repo_reindex(self, project_id, token):
        with self.context(project_id, token, write=True, roles=LEAD_ROLES) as (db, project, actor):
            self.open_repo(project)
            for item in db.scalars(
                select(m.RepoRecord).where(m.RepoRecord.project_id == project_id)
            ):
                db.delete(item)
            state = db.get(m.RepoState, project_id)
            if state:
                db.delete(state)
        return self.repo_sync(project_id, token)
