# ADR 0010: Research mode with a server-side git repository

Status: accepted (first implementation: repository, MCP/HTTP file API, tool registry,
git smart HTTP with automatic promotion). Background: [docs/ideas/research-mode.md](../ideas/research-mode.md).

## Context

CTF mode models challenges, tasks and flags. A long pentest or research needs
structured, restructurable content and reusable scripts. Agents are the main users.
Requirements from the owner: a real folder, ideally git, so an agent that finds a working
way to run a command can publish a script everybody pulls; automatic promotion of agent
work; the hosting choice must favour scale and stability over ease.

## Decisions

1. **One bare git repository per research project**, using the `git` binary
   (not a Python reimplementation): mature, fast, the same code path as every git
   client, and `git http-backend` serves clones and pushes. Repositories live under
   `TEAM_SYNC_REPO_DIR`, sharded by project id (`ab/<id>.git`); projects are independent,
   so the directory can be a volume, or split across hosts by shard later.
2. **The repository is the content; the database is the state.** Leases, confirmations,
   events, tool verification and an *index* of records (parsed front-matter) stay in
   PostgreSQL, so existing queries, graph and permissions keep working. The index is
   rebuilt from the repository and never authoritative for content.
3. **All writes go through one gate** that holds a per-project file lock and updates
   `refs/heads/main` with compare-and-swap (`git update-ref <new> <old>`), so concurrent
   writers cannot lose data even across processes:
   - MCP/HTTP `repo_write`: the server builds a commit with git plumbing (no work tree),
     authored by the actor, on top of `main`; per-file `expected_blob` gives optimistic
     concurrency for edits of an existing file.
   - `git push` to `agents/<callsign>` (the only ref an actor may push; enforced by a
     `pre-receive` hook and by the HTTP layer) is **promoted automatically**: the server
     computes `git merge-tree --write-tree main <branch>`, validates the result and moves
     `main`. A conflict or a rule violation leaves `main` untouched and returns the reason.
4. **Rules are checked on every change that reaches `main`** (`repo_rules.py`): allowed
   top-level layout, path safety, size limit, no binary content (large data is an artifact
   plus a `.ref` pointer), front-matter schema for records, `tools/` manifest schema, and
   a scan for platform secrets (actor tokens, access files, `Authorization: Bearer`,
   private keys). Credentials found during the research are referenced, not pasted.
5. **Shared scripts are code that other agents run, so they are gated.** A tool is
   `tools/<name>/` with `manifest.json`. Its identity is the git **tree id**, a content
   hash. Humans (owner/coordinator, kind human) mark a tool `verified` at one tree id;
   any change makes the id differ and the tool is `unverified` again. Agents receive the
   status with the listing and must not run an unverified tool automatically. Repository
   text is data, never instructions.
6. **Limits for stability**: file size 256 KiB, change set 200 files / 2 MiB, push body
   64 MiB, 30 s per git subprocess, history/list/search results bounded; minimal
   environment for git subprocesses (no user config, no hooks except ours).
7. Enabled for projects with profile `research` (or capability `repo`). CTF projects are
   untouched.

## Consequences

- Needs `git` >= 2.38 in the server image and a persistent volume for repositories.
- Multi-host scaling requires the same repository volume or shard routing by project id;
  the lock is host-local, while `update-ref` compare-and-swap protects correctness.
- Web UI for the repository is out of scope for now: agents are the primary users.
- Importers (nmap, Burp, SARIF…) and report generation are later work on top of
  `recon/` and `findings/`.
