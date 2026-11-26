# Idea: web control panel for agents (removed from the product)

Status: **removed** after the first test with real agents (Codex `gpt-6.1-sol`,
opencode `deepseek-v4.1-flash`, plus fake agents). It did not feel right in use. The
server API and `team-sync-runner` stay; only the browser UI is gone.

## What it was

A page **Агенти** (`g r`) with runners and their profiles, running and waiting runs,
history with output tail, a "Запустити агента" dialog, approval cards for runs
requested by other people ("Дозволити запуск"), a "process alive" badge on the agent's
profile and sounds for run start/finish/failure.

## Why it did not work

- The owner of the browser is not the owner of the process. Approving, cancelling or
  pausing a process from a page that can be opened on another device felt detached
  from the machine that actually runs the agent; the useful controls ended up on the
  runner's own local page.
- The panel showed *process* state (queued, running, exited) while people care about
  *work* state (what is each agent doing, is it stuck, did it report). Two models of
  "what an agent is doing" competed on one screen.
- Many states and words ("Дозволено, чекає вільного слота", "Процес завершився") for a
  flow where the normal case is "start, wait, read the findings".
- It encouraged launching agents by hand instead of letting the board drive work.

## What the test showed (kept as requirements for a second attempt)

1. **Agents must be sandboxed by default.** Paid models given `bash` walked the disk
   (`ls ~/Workspace`, `find /`, `curl 127.0.0.1:<other port>`) looking for missing task
   input and read scripts that contained links with tokens. opencode's `Read` was
   blocked outside the working folder but `bash` was not. A default permission block
   (bash denied except the terminal-title `printf`, `external_directory` and `webfetch`
   denied) stopped all of it. A panel that starts processes must start them locked down.
2. **Automatic work starves manual requests.** `works_tasks` profiles start one run per
   open task and fill every `max_parallel` slot, so a person's explicit request waits
   behind automatic ones. Slots need a reservation for explicit requests and experts.
3. **Limits must survive restarts.** `max_runs_per_hour` was in memory and reset on each
   runner restart, so editing the config re-opened the budget.
4. **Codex needs MCP auto-approval.** In `codex exec`, tool writes were refused until
   `mcp_servers.team-sync.default_tools_approval_mode="approve"` was set.
5. **Tasks without input are a money sink.** Agents spent most tokens looking for files
   that were never attached. A work item that needs data should say so explicitly and
   agents must stop and ask instead of searching the disk.
6. A restart of the runner kills running agents; the UI should say so before it does.

## Direction for another attempt

- Start from the *work* view: one list of agents with what each is doing and when it
  last reported; process controls (stop, pause) as a small secondary action.
- Keep approvals where the machine is (runner local page, or a notification to the
  owner), not on a shared board.
- Make "start an agent for this task" a button on the task card, not a separate page.
