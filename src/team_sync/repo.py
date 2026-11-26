"""Git layer of the research repository (no database): see docs/adr/0010-research-repository.md.

Every write that reaches refs/heads/main goes through one gate: a per-repository file
lock, the rules from repo_rules, and compare-and-swap `git update-ref`. The server never
uses a work tree; commits are built with plumbing (index file in a temp dir).
"""

import contextlib
import fcntl
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from team_sync import repo_rules as rules

MAIN = "refs/heads/main"
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
ZERO = "0" * 40
GIT_TIMEOUT = 30
LOCK_TIMEOUT = 30
MAX_COMMITS_PER_PUSH = 100
MAX_LIST = 1000
MAX_SEARCH = 100
ALLOWED_MODES = {"100644", "100755"}

SEED = {
    ".gitignore": "# Big or sensitive material belongs in artifacts (data/*.ref), not in git.\n"
    "*.zip\n*.tar\n*.tar.*\n*.gz\n*.7z\n*.pcap\n*.pcapng\n*.bin\n*.img\n*.iso\n*.exe\n"
    "*.dll\n*.so\n*.core\n*.db\n*.pem\n*.key\n.env\nvenv/\n.venv/\n__pycache__/\n"
    "node_modules/\n",
    "README.md": "# Research repository\n\nShared, structured notes of this research. "
    "Agents read and write it through the Team Sync repo tools or git.\n",
    "SCOPE.md": "# Scope\n\nWhat may be tested, from where and when. Binding for every agent.\n",
    "RULES.md": "# Rules of engagement\n\nForbidden actions, timing windows, reporting duties.\n",
    "recon/README.md": "# recon/\n\nOne markdown file per host, service, account or network "
    "(`<id>.md` with front-matter: id, title, kind).\n",
    "hypotheses/README.md": "# hypotheses/\n\nWhat we try and why (`<id>.md`: id, title, status "
    "open|confirmed|refuted, based_on, refutes). Write the hypothesis before the check.\n",
    "checks/README.md": "# checks/\n\n`checks/<id>/` holds a script, its output and `meta.json` "
    '(`{"script": "...", "exit_code": 0}`).\n',
    "findings/README.md": "# findings/\n\nConfirmed results (`<id>.md`: id, title, severity, "
    "status). Evidence by reference to checks and artifacts.\n",
    "tools/README.md": "# tools/\n\nShared scripts: `tools/<name>/manifest.json` (name, purpose, "
    "entry, language, args). A tool is run automatically only when a human marked it verified.\n",
    "report/README.md": "# report/\n\nGenerated or hand-written report material.\n",
    "notes/README.md": "# notes/\n\nFree-form working notes.\n",
    "data/README.md": "# data/\n\nPointers (`*.ref`: sha256 + size) to large files kept as "
    "artifacts.\n",
}


class RepoError(Exception):
    def __init__(self, status, code, message, **extra):
        super().__init__(message)
        self.status, self.code, self.message, self.extra = status, code, message, extra


def slug_branch(name, actor_id):
    """Branch an actor may push: agents/<callsign>-<id prefix>, always a valid ref name."""
    clean = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-.")[:50] or "agent"
    return f"agents/{clean}-{actor_id[:6]}"


def git_local(name):
    """Local part of an actor's git email: the callsign, made safe for an address."""
    return re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-.")[:64] or "agent"


def git_email(name):
    return f"{git_local(name)}@team-sync.invalid"


def clean_identity(text):
    return re.sub(r"[<>\n\x00]", "", text).strip()[:100] or "agent"


class GitRepo:
    def __init__(self, path):
        self.path = Path(path)

    # ----- plumbing ------------------------------------------------------------------
    def env(self, extra=None):
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": "/nonexistent",
            "GIT_DIR": str(self.path),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_TERMINAL_PROMPT": "0",
            "LC_ALL": "C",
        }
        # Inside a pre-receive hook the pushed objects live in a quarantine directory.
        for key in (
            "GIT_OBJECT_DIRECTORY",
            "GIT_ALTERNATE_OBJECT_DIRECTORIES",
            "GIT_QUARANTINE_PATH",
        ):
            if key in os.environ:
                env[key] = os.environ[key]
        env.update(extra or {})
        return env

    def git(self, *args, input=None, env=None, ok=(0,), timeout=GIT_TIMEOUT):
        try:
            done = subprocess.run(
                ["git", *args],
                input=input,
                capture_output=True,
                env=self.env(env),
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise RepoError(
                504, "git_timeout", f"git {args[0]} took longer than {timeout}s"
            ) from None
        except OSError as error:
            raise RepoError(503, "git_missing", f"Cannot run git: {error}") from None
        if done.returncode not in ok:
            detail = done.stderr.decode("utf-8", "replace").strip()[:300]
            raise RepoError(500, "git_failed", f"git {args[0]} failed: {detail}")
        return done

    def text(self, *args, **kwargs):
        return self.git(*args, **kwargs).stdout.decode("utf-8", "replace").strip()

    @contextlib.contextmanager
    def locked(self):
        handle = os.open(self.path / "team-sync.lock", os.O_CREAT | os.O_RDWR, 0o600)
        deadline = time.monotonic() + LOCK_TIMEOUT
        try:
            while True:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() > deadline:
                        raise RepoError(
                            503, "repo_busy", "The repository is busy; retry shortly"
                        ) from None
                    time.sleep(0.05)
            yield
        finally:
            os.close(handle)

    # ----- lifecycle -----------------------------------------------------------------
    def exists(self):
        return (self.path / "HEAD").exists()

    def ready(self):
        """Created, configured and seeded. Clients must never see a half-built repository:
        a clone of an empty one would create a root commit unrelated to main."""
        return (self.path / "team-sync-ready").exists()

    def init(self):
        """Create or finish creating the repository; call under init_lock."""
        if self.ready():
            return False
        if not self.exists():
            self.path.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(
                ["git", "init", "--bare", "--quiet", "--initial-branch=main", str(self.path)],
                check=True,
                env=self.env({"GIT_DIR": str(self.path)}),
                capture_output=True,
            )
        self.ensure_config()
        hooks = self.path / "hooks"
        hooks.mkdir(exist_ok=True)
        for stage in ("pre-receive", "post-receive"):
            hook = hooks / stage
            hook.write_text(
                '#!/bin/sh\nexec "${TEAM_SYNC_PYTHON:-python3}" -m team_sync.repo_hook '
                f"{stage}\n",
                encoding="utf-8",
            )
            hook.chmod(0o755)
        if self.head() is None:
            self.commit(
                {p: t.encode() for p, t in SEED.items()},
                "Team Sync",
                "system@team-sync.invalid",
                "Initial layout",
            )
        (self.path / "team-sync-ready").write_text("ok\n", encoding="utf-8")
        return True

    CONFIG = {
        "receive.denyDeletes": "true",
        "receive.denyNonFastForwards": "false",  # an agent owns its own branch
        "receive.fsckObjects": "true",
        "transfer.fsckObjects": "true",
        "uploadpack.allowFilter": "true",  # partial clones for large research repositories
        "uploadpack.allowReachableSHA1InWant": "true",  # lazy blob fetches of those clones
        "http.receivepack": "true",
        "gc.auto": "2000",
    }
    CONFIG_VERSION = 1

    def ensure_config(self):
        """Idempotent; repositories created by older versions pick up new settings."""
        marker = self.path / f"team-sync-config-{self.CONFIG_VERSION}"
        if marker.exists():
            return
        for key, value in self.CONFIG.items():
            self.git("config", key, value)
        marker.write_text("ok\n", encoding="utf-8")

    # ----- reading -------------------------------------------------------------------
    def head(self, ref=MAIN):
        done = self.git("rev-parse", "--verify", "-q", ref, ok=(0, 1))
        return done.stdout.decode().strip() or None

    def entry(self, path, ref=MAIN):
        """(type, blob/tree id, size) of a path, or None."""
        out = self.git("ls-tree", "-l", "-z", ref, "--", path).stdout
        for raw in out.split(b"\0"):
            if not raw:
                continue
            meta, name = raw.decode("utf-8", "replace").split("\t", 1)
            mode, kind, sha, size = meta.split()
            if name == path:
                return kind, sha, 0 if size == "-" else int(size)
        return None

    def read(self, path, ref=MAIN, limit=rules.MAX_FILE_BYTES):
        rules.check_path(path)
        found = self.entry(path, ref)
        if found is None or found[0] != "blob":
            return None
        _, sha, size = found
        if size > limit:
            raise RepoError(413, "too_large", f"File is {size} bytes; limit {limit}", path=path)
        return {
            "path": path,
            "blob": sha,
            "size": size,
            "content": self.git("cat-file", "blob", sha).stdout,
        }

    def tree(self, path="", ref=MAIN, recursive=False):
        rules.check_dir(path)
        args = ["ls-tree", "-l", "-z"] + (["-r"] if recursive else []) + [ref]
        if path:
            args += ["--", path.rstrip("/") + "/"]
        items = []
        for raw in self.git(*args).stdout.split(b"\0"):
            if not raw:
                continue
            meta, name = raw.decode("utf-8", "replace").split("\t", 1)
            mode, kind, sha, size = meta.split()
            items.append(
                {"path": name, "type": kind, "id": sha, "size": 0 if size == "-" else int(size)}
            )
            if len(items) >= MAX_LIST:
                break
        return items

    def search(self, query, prefix="", ref=MAIN, limit=MAX_SEARCH):
        rules.check_dir(prefix)
        if not query or len(query) > 200 or query.startswith("-"):
            raise RepoError(422, "bad_query", "Search text must be 1-200 characters")
        args = ["grep", "-I", "-n", "-i", "-F", "-e", query, ref, "--"]
        args.append(prefix.rstrip("/") + "/" if prefix else ".")
        done = self.git(*args, ok=(0, 1))
        hits = []
        for line in done.stdout.decode("utf-8", "replace").splitlines():
            parts = line.split(":", 3)
            if len(parts) == 4:
                hits.append({"path": parts[1], "line": int(parts[2]), "text": parts[3][:240]})
            if len(hits) >= limit:
                break
        return hits

    def history(self, path="", limit=30, ref=MAIN):
        args = ["log", "-n", str(min(limit, 100)), "--format=%H%x1f%an%x1f%ae%x1f%aI%x1f%s", ref]
        if path:
            rules.check_path(path)
            args += ["--", path]
        rows = []
        for line in self.text(*args).splitlines():
            commit, author, email, when, subject = line.split("\x1f", 4)
            rows.append(
                {
                    "commit": commit,
                    "author": author,
                    "email": email,
                    "agent": email.split("@")[0],
                    "at": when,
                    "message": subject,
                }
            )
        return rows

    def blob_sizes(self, shas):
        if not shas:
            return {}
        out = self.git("cat-file", "--batch-check", input="\n".join(shas).encode() + b"\n").stdout
        sizes = {}
        for line in out.decode().splitlines():
            parts = line.split()
            if len(parts) == 3 and parts[1] == "blob":
                sizes[parts[0]] = int(parts[2])
        return sizes

    def blobs(self, shas):
        """Contents of blobs by id in one git process (sizes were checked first)."""
        shas = list(dict.fromkeys(shas))
        if not shas:
            return {}
        out = self.git("cat-file", "--batch", input="\n".join(shas).encode() + b"\n").stdout
        data, pos = {}, 0
        for sha in shas:
            end = out.index(b"\n", pos)
            header = out[pos:end].split()
            if len(header) != 3 or header[1] != b"blob":
                raise RepoError(500, "git_failed", f"Unexpected object {sha}")
            size = int(header[2])
            data[sha] = out[end + 1 : end + 1 + size]
            pos = end + 1 + size + 1
        return data

    # ----- validation ----------------------------------------------------------------
    def changes(self, old, new, commit_mode=False):
        """[(status, path, new_mode, new_sha)] between two trees/commits (or one commit)."""
        if commit_mode:
            out = self.git("diff-tree", "--root", "-r", "--raw", "-z", "--no-renames", new).stdout
            tokens = out.split(b"\0")[1:]  # first token is the commit id
        else:
            out = self.git(
                "diff-tree", "-r", "--raw", "-z", "--no-renames", old or EMPTY_TREE, new
            ).stdout
            tokens = out.split(b"\0")
        rows = []
        for i in range(0, len(tokens) - 1, 2):
            meta = tokens[i].decode().lstrip(":").split()
            if len(meta) < 5:
                continue
            _, new_mode, _, new_sha, status = meta[:5]
            rows.append((status[0], tokens[i + 1].decode("utf-8", "replace"), new_mode, new_sha))
        return rows

    def check_changes(
        self, rows, max_files=rules.MAX_CHANGE_FILES, max_bytes=rules.MAX_CHANGE_BYTES
    ):
        """Apply the repository rules to a list of changes; returns index Records."""
        if len(rows) > max_files:
            raise RepoError(422, "too_many_files", f"At most {max_files} files per commit")
        added = [(path, mode, sha) for status, path, mode, sha in rows if status != "D"]
        for status, path, *_ in rows:
            if status == "D":
                rules.check_path(path)
        for path, mode, _ in added:
            if mode not in ALLOWED_MODES:
                raise rules.RuleError("bad_mode", "Symlinks and submodules are not allowed", path)
        sizes = self.blob_sizes([sha for _, _, sha in added])
        total = 0
        for path, _, sha in added:
            size = sizes.get(sha, 0)
            total += size
            if size > rules.MAX_FILE_BYTES:
                raise rules.RuleError(
                    "too_large", f"File is over {rules.MAX_FILE_BYTES // 1024} KiB", path
                )
        if total > max_bytes:
            raise rules.RuleError("too_large", "The change carries too much data")
        contents = self.blobs([sha for _, _, sha in added])
        return rules.check_change(
            {path: contents[sha] for path, _, sha in added}, max_files, max_bytes
        )

    def validate_range(self, base, tip):
        """Check every commit in base..tip on its own, so nothing forbidden ever enters
        history, not even in an intermediate commit that a later one removes."""
        listing = self.text(
            "rev-list",
            "--reverse",
            "--no-merges",
            "-n",
            str(MAX_COMMITS_PER_PUSH + 1),
            f"{base}..{tip}" if base else tip,
        )
        commits = listing.split()
        if len(commits) > MAX_COMMITS_PER_PUSH:
            raise RepoError(
                422, "too_many_commits", f"At most {MAX_COMMITS_PER_PUSH} new commits per push"
            )
        for commit in commits:
            self.check_changes(self.changes(None, commit, commit_mode=True))

    # ----- writing -------------------------------------------------------------------
    def commit(self, files, author_name, author_email, message, expected=None, base=MAIN, ref=MAIN):
        """files: {path: bytes | None (delete)}. One atomic commit on top of `base`, moved
        onto `ref` with compare-and-swap. Returns {commit, parent, changed}."""
        expected = expected or {}
        upserts = {p: d for p, d in files.items() if d is not None}
        rules.check_deleted([p for p, d in files.items() if d is None])
        records = rules.check_change(upserts)
        if not files:
            raise RepoError(422, "empty_change", "Nothing to commit")
        identity = {
            "GIT_AUTHOR_NAME": clean_identity(author_name),
            "GIT_AUTHOR_EMAIL": re.sub(r"[<>\s\x00]", "", author_email)[:120],
            "GIT_COMMITTER_NAME": "Team Sync",
            "GIT_COMMITTER_EMAIL": "server@team-sync.invalid",
        }
        with self.locked(), tempfile.TemporaryDirectory(prefix="ts-index-") as scratch:
            parent = self.head(base)
            for path, wanted in expected.items():
                found = self.entry(path, base)
                current = found[1] if found and found[0] == "blob" else None
                if current != wanted:
                    raise RepoError(
                        409,
                        "stale_file",
                        f"{path} changed since you read it; read it again and retry",
                        path=path,
                        current_blob=current,
                    )
            self.reject_path_conflicts(parent, upserts)
            env = {"GIT_INDEX_FILE": f"{scratch}/index", **identity}
            if parent:
                self.git("read-tree", parent, env=env)
            lines = []
            for path, data in sorted(files.items()):
                if data is None:  # mode 0 + null id removes the entry (no work tree needed)
                    lines.append(f"0 {ZERO}\t{path}")
                else:
                    blob = self.text("hash-object", "-w", "--stdin", input=data)
                    lines.append(f"100644 {blob}\t{path}")
            done = self.git(
                "update-index",
                "--index-info",
                input="\n".join(lines).encode() + b"\n",
                env=env,
                ok=(0, 128),
            )
            if done.returncode:
                raise RepoError(
                    409, "path_conflict", "A path conflicts with a file or folder of that name"
                )
            tree = self.text("write-tree", env=env)
            if parent and tree == self.text("rev-parse", f"{parent}^{{tree}}"):
                return {"commit": parent, "parent": parent, "changed": [], "records": []}
            args = ["commit-tree", tree, "-m", message[:2000] or "Update"]
            if parent:
                args[2:2] = ["-p", parent]
            commit = self.text(*args, env=env)
            self.git("update-ref", ref, commit, parent or ZERO)
        self.maintain()
        return {
            "commit": commit,
            "parent": parent,
            "changed": sorted(files),
            "records": records,
        }

    def reject_path_conflicts(self, parent, upserts):
        """A file may not replace a folder or sit below a file: git would silently drop the
        old entry, which is data loss."""
        if not parent or not upserts:
            return
        candidates = set(upserts)
        for path in upserts:
            parts = path.split("/")
            candidates.update("/".join(parts[:n]) for n in range(1, len(parts)))
        out = self.git("ls-tree", "-z", parent, "--", *sorted(candidates)).stdout
        kinds = {}
        for raw in out.split(b"\0"):
            if raw:
                meta, name = raw.decode("utf-8", "replace").split("\t", 1)
                kinds[name] = meta.split()[1]
        for path in upserts:
            parts = path.split("/")
            below_file = any(kinds.get("/".join(parts[:n])) == "blob" for n in range(1, len(parts)))
            if below_file or kinds.get(path) == "tree":
                raise RepoError(
                    409, "path_conflict", f"{path} conflicts with a file or folder of that name"
                )

    def check_authors(self, base, tip, name, email):
        """Commits must carry the pusher's identity (person name + agent callsign email), so the
        history can be indexed by who did the work; nothing else is trustworthy in a commit."""
        rows = self.text(
            "log", "--no-merges", "-n", str(MAX_COMMITS_PER_PUSH + 1), "--format=%H%x1f%an%x1f%ae",
            f"{base}..{tip}" if base else tip,
        )  # fmt: skip
        for line in rows.splitlines():
            commit, got_name, got_email = line.split("\x1f")
            if got_name.casefold() != name.casefold() or got_email.casefold() != email.casefold():
                raise rules.RuleError(
                    "author",
                    f"commit {commit[:8]} is authored as {got_name} <{got_email}>, but you are "
                    f"{name} <{email}>. Run: git config user.name '{name}' && git config "
                    f"user.email '{email}' && git rebase -r --root --exec 'git commit --amend "
                    "--no-edit --reset-author' (or amend the listed commits)",
                    commit[:8],
                )

    def authors(self, old, head):
        """{path: author email} of the latest commit that touched each path in old..head."""
        span = f"{old}..{head}" if old else head
        out = self.text("log", "--name-only", "--no-renames", "--format=%x1e%ae", span)
        found = {}
        for block in out.split("\x1e"):
            lines = [line for line in block.splitlines() if line.strip()]
            if len(lines) > 1:
                for path in lines[1:]:
                    found.setdefault(path, lines[0])
        return found

    def promote(self, branch, actor_name="Team Sync"):
        """Move main to include `branch` (fast-forward or a server-made merge commit)."""
        with self.locked():
            tip = self.head(f"refs/heads/{branch}")
            main = self.head()
            if tip is None:
                raise RepoError(404, "no_branch", f"Branch {branch} does not exist")
            if self.git("merge-base", "--is-ancestor", tip, main, ok=(0, 1)).returncode == 0:
                return {"status": "up_to_date", "main": main}
            if self.git("merge-base", "--is-ancestor", main, tip, ok=(0, 1)).returncode == 0:
                new = tip
            else:
                merged = self.git("merge-tree", "--write-tree", "--name-only", main, tip, ok=(0, 1))
                lines = merged.stdout.decode("utf-8", "replace").splitlines()
                if merged.returncode == 1:
                    files = [
                        x for x in lines[1:] if x and not x.startswith(("CONFLICT", "Auto-merging"))
                    ]
                    raise RepoError(
                        409,
                        "merge_conflict",
                        "main changed the same lines; run `git fetch && git rebase origin/main` "
                        "(or merge), resolve and push again",
                        files=files[:20],
                    )
                tree = lines[0].strip()
                new = self.text(
                    "commit-tree",
                    tree,
                    "-p",
                    main,
                    "-p",
                    tip,
                    "-m",
                    f"Merge {branch}",
                    env={
                        "GIT_AUTHOR_NAME": clean_identity(actor_name),
                        "GIT_AUTHOR_EMAIL": "agent@team-sync.invalid",
                        "GIT_COMMITTER_NAME": "Team Sync",
                        "GIT_COMMITTER_EMAIL": "server@team-sync.invalid",
                    },
                )
            self.check_changes(
                self.changes(main, new), rules.MAX_PROMOTE_FILES, rules.MAX_PROMOTE_BYTES
            )
            self.git("update-ref", MAIN, new, main)
        self.maintain()
        return {"status": "promoted", "main": new, "previous": main}

    def maintain(self):
        with contextlib.suppress(RepoError):
            self.git("gc", "--auto", "--quiet", timeout=60)

    def tool_tree(self, name, ref=MAIN):
        found = self.entry(f"tools/{name}", ref)
        return found[1] if found and found[0] == "tree" else None


@contextlib.contextmanager
def init_lock(root):
    root.mkdir(parents=True, exist_ok=True)
    handle = os.open(root / ".init.lock", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield
    finally:
        os.close(handle)


MAX_PUSH_BYTES = 64 * 1024 * 1024
HTTP_TIMEOUT = 300


def http_backend(repo, method, rest, query, content_type, encoding, body, actor, branch):
    """Run `git http-backend` (smart HTTP) for one request. Returns (status, headers, chunks).

    The body is fed from a thread and the response streamed, so large fetches do not sit in
    memory. Push policy is enforced by the hooks installed in the repository."""
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": "/nonexistent",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_HTTP_EXPORT_ALL": "1",
        "GIT_PROJECT_ROOT": str(repo.path.parent),
        "PATH_INFO": f"/{repo.path.name}/{rest}",
        "REQUEST_METHOD": method,
        "QUERY_STRING": query,
        "CONTENT_TYPE": content_type or "",
        "CONTENT_LENGTH": str(len(body)),
        "REMOTE_USER": clean_identity(actor["name"]),
        "REMOTE_ADDR": "127.0.0.1",
        "TEAM_SYNC_BRANCH": branch,
        "TEAM_SYNC_ACTOR_NAME": clean_identity(actor["name"]),
        "TEAM_SYNC_GIT_NAME": actor["git_name"],
        "TEAM_SYNC_GIT_EMAIL": actor["git_email"],
        "TEAM_SYNC_PYTHON": sys.executable,
    }
    if encoding:
        env["HTTP_CONTENT_ENCODING"] = encoding
    process = subprocess.Popen(
        ["git", "http-backend"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=env,
    )

    def feed():
        with contextlib.suppress(OSError):
            process.stdin.write(body)
        with contextlib.suppress(OSError):
            process.stdin.close()

    threading.Thread(target=feed, daemon=True).start()
    headers = {}
    while True:
        line = process.stdout.readline()
        if line in (b"\r\n", b"\n", b""):
            break
        key, _, value = line.decode("latin-1").partition(":")
        headers[key.strip()] = value.strip()
    status = int(headers.pop("Status", "200").split()[0])

    def chunks():
        deadline = time.monotonic() + HTTP_TIMEOUT
        try:
            while True:
                data = process.stdout.read(65536)
                if not data:
                    break
                yield data
                if time.monotonic() > deadline:
                    process.kill()
                    break
        finally:
            process.stdout.close()
            process.wait()

    return status, headers, chunks()
