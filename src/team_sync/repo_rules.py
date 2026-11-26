"""Rules every change to a research repository must satisfy before it reaches main.

Pure functions, no I/O: the same checks run for MCP/HTTP writes and for pushed branches,
and they are easy to test exhaustively. See docs/adr/0010-research-repository.md.
"""

import json
import re
from dataclasses import dataclass, field

MAX_FILE_BYTES = 256 * 1024
MAX_CHANGE_FILES = 200
MAX_CHANGE_BYTES = 2 * 1024 * 1024
# A pushed branch is promoted as one diff: up to 100 commits of the size above.
MAX_PROMOTE_FILES = 10_000
MAX_PROMOTE_BYTES = 64 * 1024 * 1024
MAX_PATH_LENGTH = 200
MAX_DEPTH = 8

TOP_FILES = {"SCOPE.md", "RULES.md", "README.md"}
TOP_DIRS = {"recon", "hypotheses", "checks", "findings", "tools", "report", "notes", "data"}

SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{2,63}$")
SEGMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")

STATUSES = {
    "hypothesis": {"open", "confirmed", "refuted"},
    "finding": {"draft", "confirmed"},
}
SEVERITIES = {"info", "low", "medium", "high", "critical"}
RECON_KINDS = {"host", "service", "account", "network", "asset", "note"}


class RuleError(ValueError):
    def __init__(self, code, message, path=""):
        super().__init__(message)
        self.code, self.message, self.path = code, message, path

    def as_dict(self):
        return {"code": self.code, "message": self.message, "path": self.path}


TEMPLATES = {
    "hypotheses/<id>.md": "---\nid: <id>\ntitle: Short claim to test\nstatus: open\n"
    "based_on: [other-id]\nrefutes: []\n---\nWhy, and how it would be confirmed.\n",
    "findings/<id>.md": "---\nid: <id>\ntitle: What was found\nseverity: medium\n"
    "status: draft\nbased_on: [hypothesis-id]\n---\nEvidence and reproduction.\n",
    "recon/<id>.md": "---\nid: <id>\ntitle: Host, service or account\nkind: host\n---\n"
    "What is known about it.\n",
    "checks/<id>/meta.json": '{"script": "run.sh", "exit_code": 0}',
    "tools/<name>/manifest.json": '{"name": "<name>", "purpose": "What it does", '
    '"entry": "run.sh", "language": "sh", "args": ["host"]}',
    "data/<name>.ref": '{"sha256": "<64 hex chars>", "size": 12345, "source": "artifact id"}',
}


@dataclass
class Record:
    """What the database index stores about one repository file."""

    path: str
    kind: str = "document"
    record_id: str = ""
    title: str = ""
    status: str = ""
    severity: str = ""
    based_on: list = field(default_factory=list)
    refutes: list = field(default_factory=list)


# ----- paths ----------------------------------------------------------------------------


def check_dir(path):
    """A folder path for listing/searching: same segment rules, top level must be a folder."""
    if not path:
        return
    parts = path.strip("/").split("/")
    if len(parts) > MAX_DEPTH or any(not SEGMENT.match(part) for part in parts):
        raise RuleError("bad_path", "Not a valid folder path", path[:80])
    if parts[0] not in TOP_DIRS:
        raise RuleError("bad_layout", f"Top-level folders are {sorted(TOP_DIRS)}", path[:80])


DOT_FILES = {".gitignore", ".gitattributes"}


def check_path(path):
    if path in DOT_FILES:
        return [path]
    if not isinstance(path, str) or not path or len(path) > MAX_PATH_LENGTH:
        raise RuleError("bad_path", "Path must be 1-200 characters", str(path)[:80])
    if path.startswith("/") or path.endswith("/") or "\\" in path or "\x00" in path:
        raise RuleError("bad_path", "Use a relative path with forward slashes", path)
    parts = path.split("/")
    if len(parts) > MAX_DEPTH:
        raise RuleError("bad_path", f"At most {MAX_DEPTH} path levels", path)
    for part in parts:
        if part in {".", ".."} or not SEGMENT.match(part):
            raise RuleError(
                "bad_path",
                "Path segments use letters, digits, '.', '_' and '-', and do not start with a dot",
                path,
            )
    if len(parts) == 1:
        if path not in TOP_FILES:
            raise RuleError(
                "bad_layout", f"Top-level files are {sorted(TOP_FILES)}; use a folder", path
            )
    elif parts[0] not in TOP_DIRS:
        raise RuleError("bad_layout", f"Top-level folders are {sorted(TOP_DIRS)}", path)
    return parts


# ----- content --------------------------------------------------------------------------

SECRETS = {
    "a private key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "a bearer credential": re.compile(
        r"(?i)authorization\s*[:=]\s*bearer\s+[A-Za-z0-9._~+/=-]{16,}"
    ),
    "a Team Sync token": re.compile(
        r"(?i)(?:team_sync_token|\"token\"|'token'|\btoken\b)\s*[:=]\s*[\"']?[A-Za-z0-9_-]{40,}"
    ),
    "a Team Sync access file": re.compile(r"\"project_id\"\s*:[^}]{0,400}\"token\"\s*:"),
    "a Team Sync join link": re.compile(r"#join=[A-Za-z0-9_-]{40,}"),
}


def check_text(path, data):
    if len(data) > MAX_FILE_BYTES:
        raise RuleError(
            "too_large",
            f"File is over {MAX_FILE_BYTES // 1024} KiB. Publish it as an artifact and commit "
            "a .ref pointer (JSON with sha256 and size)",
            path,
        )
    if b"\x00" in data:
        raise RuleError("binary", "Binary content is not stored; use an artifact + .ref", path)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise RuleError(
            "binary", "Files must be UTF-8 text; use an artifact + .ref", path
        ) from None
    for what, pattern in SECRETS.items():
        if pattern.search(text):
            raise RuleError(
                "secret",
                f"The file contains {what}. Never commit platform credentials; refer to "
                "found credentials by artifact or redact them",
                path,
            )
    return text


def front_matter(path, text):
    """Strict `key: value` / `key: [a, b]` block between two `---` lines."""
    if not text.startswith("---\n"):
        raise RuleError("front_matter", "File must start with a front-matter block (---)", path)
    end = text.find("\n---\n", 4)
    if end == -1:
        end = len(text) - 4 if text.endswith("\n---") else -1
    if end == -1:
        raise RuleError("front_matter", "Front-matter block is not closed with ---", path)
    values = {}
    for line in text[4:end].splitlines():
        if not line.strip():
            continue
        match = re.match(r"^([a-z_]+):\s*(.*)$", line)
        if not match:
            raise RuleError("front_matter", f"Cannot read front-matter line: {line[:60]!r}", path)
        key, raw = match.groups()
        raw = raw.strip()
        if raw.startswith("["):
            if not raw.endswith("]"):
                raise RuleError("front_matter", f"Unclosed list in {key}", path)
            inner = raw[1:-1].strip()
            values[key] = [item.strip().strip("'\"") for item in inner.split(",")] if inner else []
        else:
            values[key] = raw.strip("'\"")
    return values


def _ids(path, meta, key):
    items = meta.get(key, [])
    if not isinstance(items, list) or not all(SLUG.match(item) for item in items):
        raise RuleError("front_matter", f"{key} must be a list of record ids", path)
    if len(items) > 50:
        raise RuleError("front_matter", f"{key} lists more than 50 records", path)
    return items


def _record(path, parts, text, kind):
    meta = front_matter(path, text)
    stem = parts[-1][: -len(".md")]
    record_id = meta.get("id", "")
    if not SLUG.match(record_id):
        raise RuleError("front_matter", "id must be 3-64 chars: a-z, 0-9 and '-'", path)
    if record_id != stem:
        raise RuleError("front_matter", f"id must equal the file name ({stem})", path)
    title = meta.get("title", "")
    if not title or len(title) > 200:
        raise RuleError("front_matter", "title is required (up to 200 characters)", path)
    record = Record(path, kind, record_id, title)
    if kind in STATUSES:
        record.status = meta.get("status", "")
        if record.status not in STATUSES[kind]:
            raise RuleError("front_matter", f"status must be one of {sorted(STATUSES[kind])}", path)
    if kind == "finding":
        record.severity = meta.get("severity", "")
        if record.severity not in SEVERITIES:
            raise RuleError("front_matter", f"severity must be one of {sorted(SEVERITIES)}", path)
    if kind == "recon":
        record.status = meta.get("kind", "")
        if record.status not in RECON_KINDS:
            raise RuleError("front_matter", f"kind must be one of {sorted(RECON_KINDS)}", path)
    if kind in {"hypothesis", "finding"}:
        record.based_on = _ids(path, meta, "based_on")
        record.refutes = _ids(path, meta, "refutes")
    return record


def _json_object(path, text):
    try:
        value = json.loads(text)
    except ValueError:
        raise RuleError("bad_json", "File must be valid JSON", path) from None
    if not isinstance(value, dict):
        raise RuleError("bad_json", "File must contain a JSON object", path)
    return value


def check_file(path, data):
    """Validate one file for its place in the layout; returns its index Record."""
    parts = check_path(path)
    text = check_text(path, data)
    name, top = parts[-1], parts[0]
    if path.endswith(".ref"):
        meta = _json_object(path, text)
        if not HEX64.match(str(meta.get("sha256", ""))) or not isinstance(meta.get("size"), int):
            raise RuleError("bad_ref", "A .ref file needs sha256 (64 hex) and integer size", path)
        return Record(path, "ref", title=name)
    if name == "README.md" or len(parts) == 1:
        return Record(path, "document", title=name)
    if top in {"hypotheses", "findings", "recon"} and name.endswith(".md"):
        kind = {"hypotheses": "hypothesis", "findings": "finding", "recon": "recon"}[top]
        return _record(path, parts, text, kind)
    if top in {"hypotheses", "findings", "recon"}:
        raise RuleError("bad_layout", f"{top}/ holds markdown records (<id>.md)", path)
    if top == "checks":
        if len(parts) < 3:
            raise RuleError("bad_layout", "Checks live in checks/<id>/ folders", path)
        if not SLUG.match(parts[1]):
            raise RuleError("bad_layout", "Check folder name must be a record id", path)
        if name == "meta.json" and len(parts) == 3:
            meta = _json_object(path, text)
            if not isinstance(meta.get("script"), str) or not isinstance(
                meta.get("exit_code"), int
            ):
                raise RuleError(
                    "bad_json", "checks/<id>/meta.json needs script (text) and exit_code", path
                )
            return Record(path, "check", parts[1], str(meta["script"])[:200])
        return Record(path, "document", title=name)
    if top == "tools":
        if len(parts) < 3:
            raise RuleError("bad_layout", "Tools live in tools/<name>/ folders", path)
        if not SLUG.match(parts[1]):
            raise RuleError("bad_layout", "Tool folder name: a-z, 0-9 and '-'", path)
        if name == "manifest.json" and len(parts) == 3:
            meta = _json_object(path, text)
            if meta.get("name") != parts[1]:
                raise RuleError("bad_json", "manifest name must equal the folder name", path)
            for key in ("purpose", "entry", "language"):
                if not isinstance(meta.get(key), str) or not meta[key].strip():
                    raise RuleError("bad_json", f"manifest needs {key}", path)
            if len(meta["purpose"]) > 300 or len(meta["entry"]) > 100:
                raise RuleError("bad_json", "manifest purpose/entry too long", path)
            args = meta.get("args", [])
            if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
                raise RuleError("bad_json", "manifest args must be a list of text", path)
            return Record(path, "tool", parts[1], meta["purpose"][:200])
        return Record(path, "document", title=name)
    return Record(path, "document", title=name)


def check_change(files, max_files=MAX_CHANGE_FILES, max_bytes=MAX_CHANGE_BYTES):
    """files: {path: bytes} for added/modified paths. Validates every file and the totals."""
    if len(files) > max_files:
        raise RuleError("too_many_files", f"At most {max_files} files per change")
    if sum(len(data) for data in files.values()) > max_bytes:
        raise RuleError("too_large", f"A change may carry at most {max_bytes // 1024} KiB")
    return [check_file(path, data) for path, data in sorted(files.items())]


def check_deleted(paths):
    for path in paths:
        check_path(path)


def schema_summary():
    """What a writer needs to know before the first push, for repo_info."""
    return {
        "templates": TEMPLATES,
        "values": {
            "hypothesis_status": sorted(STATUSES["hypothesis"]),
            "finding_status": sorted(STATUSES["finding"]),
            "finding_severity": sorted(SEVERITIES),
            "recon_kind": sorted(RECON_KINDS),
        },
        "rules": [
            "id: 3-64 chars a-z 0-9 '-', and equal to the file name without .md",
            "checks live in checks/<id>/ with meta.json; tools in tools/<name>/ with manifest.json",
            "text only, up to 256 KiB per file; large files = artifact + a .ref JSON pointer",
            "no platform tokens/keys; path segments cannot start with '.' (except .gitignore)",
        ],
    }
