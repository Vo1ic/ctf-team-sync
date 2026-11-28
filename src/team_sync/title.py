"""Set the terminal tab/window title of the host that runs this MCP server.

An agent cannot do it: the `printf` it runs goes into the host's captured tool output, not
to the terminal. The MCP process, however, is a descendant of the host, so it can find the
host's terminal device and write the escape sequences there itself."""

import os
import re
import stat

PROC = "/proc"


def clean(title):
    return re.sub(r"[\x00-\x1f\x7f]", "", title)[:120]


def host_tty(start=None):
    """The terminal device of the nearest ancestor (or self) that has one, else None."""
    pid = start or os.getpid()
    for _ in range(16):
        for number in (0, 1, 2):
            try:
                target = os.readlink(f"{PROC}/{pid}/fd/{number}")
            except OSError:
                continue
            if target.startswith(("/dev/pts/", "/dev/tty")) and os.path.exists(target):
                return target
        try:
            with open(f"{PROC}/{pid}/stat", encoding="utf-8") as handle:
                pid = int(handle.read().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            return None
        if pid <= 1:
            return None
    return None


def sequences(title):
    title = clean(title)
    return (
        f"\033]0;{title}\007"  # terminal/tab title (xterm, kitty, wezterm, gnome-terminal...)
        f"\033]2;{title}\007"  # window title
        f"\033]30;{title}\007"  # Konsole tab title
        f"\033k{title}\033\\"  # tmux / screen window name
    )


def title_file(device, root=None):
    """Where the session title for the host on `device` is kept for host plugins."""
    from team_sync import identity

    key = re.sub(r"[^A-Za-z0-9]+", "_", device).strip("_")
    return (root or identity.state_root()) / "titles" / f"{key}.txt"


def remember(title, device):
    """Leave the title where the host's plugin can read it (opencode renames its session)."""
    if not device or os.environ.get("TEAM_SYNC_NO_TITLE"):
        return None
    path = title_file(device)
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        path.write_text(clean(title) + "\n", encoding="utf-8")
        os.chmod(path, 0o600)
    except OSError:
        return None
    return path


def set_title(title, device=None):
    """Write the title to the host's terminal. Returns the device used, or None."""
    if device is None:
        if os.environ.get("TEAM_SYNC_NO_TITLE"):  # the opt-out covers automatic discovery
            return None
        device = host_tty()
    if not device:
        return None
    try:
        if os.stat(device).st_uid != os.getuid() or not stat.S_ISCHR(os.stat(device).st_mode):
            return None
        descriptor = os.open(device, os.O_WRONLY | os.O_NOCTTY | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        os.write(descriptor, sequences(title).encode("utf-8"))
    except OSError:
        return None
    finally:
        os.close(descriptor)
    return device
