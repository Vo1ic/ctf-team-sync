"""opencode plugin that names each session "<project> · <callsign>".

The MCP server (child of opencode) leaves the title in a small file keyed by the terminal
device (title.remember); this plugin, running inside the same opencode, reads it and calls
the session API. It re-applies the title whenever opencode regenerates its own."""

PLUGIN_PATH = ".opencode/plugins/team-sync-title.js"

PLUGIN = r"""// Installed by `team-sync-agent connect`.
// Renames the opencode session to "<project> · <callsign>".
import { readFileSync, readlinkSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";

function device() {
  for (const fd of [0, 1, 2]) {
    try {
      const target = readlinkSync(`/proc/self/fd/${fd}`);
      if (target.startsWith("/dev/pts/") || target.startsWith("/dev/tty")) return target;
    } catch {}
  }
  return null;
}

function wanted() {
  if (process.env.TEAM_SYNC_TITLE_FILE) return read(process.env.TEAM_SYNC_TITLE_FILE);
  const tty = device();
  if (!tty) return null;
  const state =
    process.env.TEAM_SYNC_STATE_DIR ||
    join(process.env.XDG_STATE_HOME || join(homedir(), ".local", "state"), "team-sync");
  const key = tty.replace(/[^A-Za-z0-9]+/g, "_").replace(/^_+|_+$/g, "");
  return read(join(state, "titles", `${key}.txt`));
}

function read(path) {
  try {
    return readFileSync(path, "utf8").trim() || null;
  } catch {
    return null;
  }
}

export const TeamSyncTitle = async ({ client }) => {
  const done = new Map();
  return {
    event: async ({ event }) => {
      if (!["session.created", "session.updated", "session.idle"].includes(event.type)) return;
      const info = event.properties?.info;
      const id = info?.id || event.properties?.sessionID;
      if (!id || info?.parentID) return;
      const want = wanted();
      if (!want) return;
      let current = info?.title;
      if (current === undefined) {
        const found = await client.session.get({ path: { id } }).catch(() => null);
        current = found?.data?.title;
        if (found?.data?.parentID) return;
      }
      if (current === want && done.get(id) === want) return;
      done.set(id, want);
      if (current !== want) {
        await client.session.update({ path: { id }, body: { title: want } }).catch(() => {});
      }
    },
  };
};
"""
