"""What this machine can do, measured locally by `connect` (no network, no model)."""

import os
import platform
import shutil
import subprocess
from pathlib import Path


def _read(path):
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def cpu_model():
    for line in _read("/proc/cpuinfo").splitlines():
        if line.lower().startswith("model name"):
            return line.split(":", 1)[1].strip()
    if platform.system() == "Darwin":
        return _run(["sysctl", "-n", "machdep.cpu.brand_string"])
    return platform.processor() or platform.machine()


def memory_gb():
    for line in _read("/proc/meminfo").splitlines():
        if line.startswith("MemTotal:"):
            return round(int(line.split()[1]) / 1024 / 1024, 1)
    if platform.system() == "Darwin":
        value = _run(["sysctl", "-n", "hw.memsize"])
        return round(int(value) / 1024**3, 1) if value.isdigit() else 0
    return 0


def _run(command):
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def gpu():
    """(name, memory in GB) of the first NVIDIA GPU, else what lspci names, else nothing."""
    if shutil.which("nvidia-smi"):
        out = _run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"])
        if out:
            name, _, memory = out.splitlines()[0].partition(",")
            try:
                return name.strip(), round(float(memory) / 1024, 1)
            except ValueError:
                return name.strip(), 0
    if shutil.which("lspci"):
        for line in _run(["lspci"]).splitlines():
            if any(word in line for word in ("VGA compatible", "3D controller")):
                return line.split(":", 2)[-1].strip()[:200], 0
    return "", 0


def describe(folder):
    name, gpu_memory = gpu()
    try:
        free = round(shutil.disk_usage(folder).free / 1024**3, 1)
    except OSError:
        free = 0
    return {
        "cpu": cpu_model()[:120],
        "cores": os.cpu_count() or 0,
        "memory_gb": memory_gb(),
        "gpu": name,
        "gpu_memory_gb": gpu_memory,
        "disk_free_gb": free,
        "os": f"{platform.system()} {platform.release()}"[:120],
    }
