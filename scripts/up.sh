#!/usr/bin/env bash
# Everything for the owner in one command; an agent runs it from a one-line prompt.
#   scripts/up.sh "CTF Lviv 2026" Vo1ic            server + project + web link (no agents)
#   scripts/up.sh "CTF Lviv 2026" Vo1ic --agents   also keep agents on call on this machine
#   scripts/up.sh --stop "CTF Lviv 2026"           stop this machine's agents
# Safe to re-run: an existing project and a running runner are reused.
# No agents are started by default: you choose which ones, in the web or the runner config.
set -euo pipefail
cd "$(dirname "$0")/.."

slug() {
  python3 -c 'import re,sys; s=re.sub(r"[^0-9A-Za-zЀ-ӿ]+","-",sys.argv[1]).strip("-").lower(); print(s[:60] or "item")' "$1"
}
data_dir() { if [ -f ".team-sync/$1/owner.json" ]; then echo ".team-sync/$1"; else echo "team-sync-access/$1"; fi; }

if [ "${1:-}" = "--stop" ]; then
  DIR="$(data_dir "$(slug "${2:?usage: scripts/up.sh --stop \"CTF name\"}")")"
  uv run team-sync-runner --config "$DIR/runner.toml" --stop
  exit 0
fi

NAME="${1:?usage: scripts/up.sh \"CTF name\" OwnerNickname [--agents]}"
OWNER="${2:?usage: scripts/up.sh \"CTF name\" OwnerNickname [--agents]}"
AGENTS="${3:-}"
command -v uv >/dev/null 2>&1 || {
  echo "uv is required on this machine (https://docs.astral.sh/uv/)" >&2
  exit 2
}

scripts/quickstart.sh "$NAME" "$OWNER"
DIR="$(data_dir "$(slug "$NAME")")"
OWNER_FILE="$DIR/owner.json"
CONFIG="$DIR/runner.toml"

if [ "$AGENTS" = "--agents" ]; then
  echo
  if [ ! -f "$CONFIG" ]; then
    uv run team-sync-runner --config "$CONFIG" --init --detect --access-file "$OWNER_FILE" ||
      echo "No agent CLI found: install claude or opencode, then re-run with --agents."
  fi
  if [ -f "$CONFIG" ]; then
    uv run team-sync-runner --config "$CONFIG" --check && uv run team-sync-runner --config "$CONFIG" --background
  fi
fi

WEB="$(uv run team-sync-agent --access-file "$OWNER_FILE" web-link)"
echo
echo "================================================================"
echo "OPEN THE WEB (this link logs you in as the owner; do not share):"
echo
echo "  $WEB"
echo
echo "Files (one visible folder):"
echo "  $PWD/$DIR/owner.json    you, the owner (private)"
echo "  $PWD/$DIR/invite.json   give this to teammates"
if [ -f "$CONFIG" ]; then echo "  $PWD/$CONFIG   agents on this machine (runner)"; fi
echo
echo "Connect an agent session (writes the MCP config into the folder it works in):"
echo "  uv run team-sync-agent --access-file $PWD/$OWNER_FILE connect --host opencode|claude-code|codex --dir <folder>"
echo "Prompts for agents: the web page «Промпти» or"
echo "  uv run team-sync-agent --access-file $PWD/$OWNER_FILE prompts"
echo "================================================================"
