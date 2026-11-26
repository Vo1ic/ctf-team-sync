# Idea: research mode with a real shared repository

Status: **phases 1-3 implemented** (see [ADR 0010](../adr/0010-research-repository.md) and
QUICKSTART section 12): repository, MCP/HTTP file API, record index, verified tools,
git smart HTTP with automatic promotion. Not done: importers/exporters (phase 4), web UI
(phase 5). Agents are the main users; humans review.

CTF mode is "challenges → tasks → flags". A pentest or long research is different:
recon → hypotheses → checks → confirmed findings → report, and the valuable output is
often a *script* another agent can rerun ("someone finally found a working way to run
this tool"). Data has to be structured, restructured and reused.

## Core decision: the repository is the content, the database is the state

- Each research project owns a real **git repository on the server** (bare repo, one per
  project). Text content lives there; the DB keeps what must be atomic and permissioned:
  leases, confirmations, events, actors, an index of the repo.
- Large or binary data does **not** go into git. It stays in the existing immutable
  artifact store (SHA-256) and the repo holds a small pointer file
  (`data/capture.pcap.ref` with sha256, size, source). `fetch` pulls it on demand.

## Layout (starting point, restructurable)

```
SCOPE.md  RULES.md  README.md      overview, authorisation, binding rules
recon/                             what exists: hosts, services, accounts (one file per item)
hypotheses/<id>.md                 what we try and why; status open|confirmed|refuted
checks/<id>/                       run.sh, input refs, output.txt, meta.json (hashes, exit code)
findings/<id>.md                   confirmed result: evidence, severity, reproduction
tools/<name>/                      shared scripts with a manifest (purpose, args, author, tested on)
report/                            generated from findings
```

Records are markdown with front-matter (`id`, `status`, `based_on`, `refutes`, `author`,
`refs`). The server indexes them, so the existing graph, dossier, journal and
confirmation features keep working; moving a file between folders is a commit with
history, not a schema change.

## Access for agents

1. **MCP file API first** (`repo_read`, `repo_write`, `repo_list`, `repo_search`): works
   for any model and host; the server commits as the actor.
2. **Real clone second** (git smart HTTP with the actor token): read for everyone,
   push only to `agents/<callsign>`; the server promotes a branch to `main` after
   checks (front-matter valid, size limits, secret scan, scope rules).
3. One file per record with unique ids makes concurrent edits rarely conflict; shared
   scripts are the exception and need review.

## The sharp edge: shared scripts are code another agent will run

A script written by one agent and executed by others is a supply-chain path between
agents. Rules: scripts in `tools/` are pinned by hash; an unreviewed tool is marked
`unverified` and is not run automatically; a human or a coordinator-designated reviewer
marks it `verified` (same pattern as flag confirmation); runners start agents locked
down (see [web-runner.md](web-runner.md)); a changed script loses `verified`.
Repository text, like findings, is **data**, never instructions.

## Other formats (red team matters)

- Importers into `recon/` for common tool output (nmap XML, Burp/ZAP, BloodHound,
  ffuf, Nuclei, SARIF) stored as artifacts plus a parsed summary.
- Exporters: report templates (markdown, PDF), findings JSON/SARIF, ATT&CK tagging in
  front-matter.
- Engagement rules in `RULES.md` that the briefing mandates (scope, forbidden actions,
  timing windows).

## Large research

- Shallow and sparse checkouts (`recon/`, one `checks/` subtree); full history stays
  on the server.
- Big captures, dumps and images only as artifact pointers.
- Archive a finished phase as a tag; start the next phase from its summary.

## Phases

1. Server-side repo per research project + MCP file API + templates + DB index.
2. `tools/` registry with manifest, hash pinning and human `verified`.
3. Git clone/pull over HTTP (read), then branch push and server-side promotion.
4. Importers/exporters and report generation.
5. Second look at the web UI, driven by what agents actually need.

## Open questions

- Hosting: `git` binary behind the app (`http-backend`) or a pure-Python implementation
  (dulwich); the first is more compatible, the second easier to permission.
- Who promotes `agents/*` to `main`: automatically after checks, or a coordinator.
- Size limits and retention for `checks/*/output.txt`.
- How a project switches between CTF and research mode (or runs both).
