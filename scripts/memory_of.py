"""How much memory a program takes, on all three systems, and whether the file of a model is mapped in it.

What the system counts as in memory includes pages of files, which it can take back at any time. The highest value ever is kept by the
system itself, not sampled: VmHWM on Linux, the peak working set on Windows. macOS tells it only to the parent, after the end: `end()`."""
from __future__ import annotations

import ctypes
import os
import re
import subprocess
import sys
from pathlib import Path

MB = 1 << 20


def _of_a_mac(pid: int) -> dict:
    """proc_pid_rusage(), RUSAGE_INFO_V4: a UUID, then 35 numbers. The footprint is what Activity Monitor shows: without clean pages of files."""
    room = (ctypes.c_uint64 * 64)()
    if ctypes.CDLL(None).proc_pid_rusage(pid, 4, ctypes.byref(room)):
        raise OSError("proc_pid_rusage")
    numbers = room[2:]
    return {"now_mb": numbers[6] // MB, "footprint_mb": numbers[7] // MB, "most_footprint_mb": numbers[28] // MB}


def memory(pid: int) -> dict:
    if sys.platform == "linux":
        lines = dict(x.split(":", 1) for x in Path(f"/proc/{pid}/status").read_text().splitlines())
        return {name: int(lines[of].split()[0]) // 1024 for name, of in (("now_mb", "VmRSS"), ("most_mb", "VmHWM"), ("of_files_mb", "RssFile"))}
    if sys.platform == "darwin":
        return _of_a_mac(pid)
    import psutil
    all_of_it = psutil.Process(pid).memory_full_info()
    return {"now_mb": all_of_it.wset // MB, "most_mb": all_of_it.peak_wset // MB, "of_files_mb": (all_of_it.wset - all_of_it.uss) // MB,
            "own_mb": all_of_it.private // MB, "most_own_mb": all_of_it.peak_pagefile // MB}


def end(pid: int) -> int | None:
    """Waits for the end of a child. On macOS: the most memory it ever had, in MB."""
    if sys.platform != "darwin":
        return None
    return os.wait4(pid, 0)[2].ru_maxrss // MB


def _vmmap(how: str, pid: int) -> subprocess.CompletedProcess:
    for before in ([], ["sudo", "-n"]):
        said = subprocess.run([*before, "vmmap", how, str(pid)], capture_output=True, text=True, timeout=120)
        if said.returncode == 0:
            break
    return said


def mapped(pid: int, name: str) -> dict:
    """How much of the file `name` is mapped in the program, and, where the system says so, how much of that is in memory."""
    size = there = 0.0
    if sys.platform == "linux":
        ours = False
        for line in Path(f"/proc/{pid}/smaps").read_text().splitlines():
            if re.match(r"[0-9a-f]+-[0-9a-f]+ ", line):
                ours = line.endswith(name)
            elif ours and line.startswith(("Size:", "Rss:")):
                size, there = (size + int(line.split()[1]) / 1024, there) if line[0] == "S" else (size, there + int(line.split()[1]) / 1024)
        return {"mapped_mb": round(size), "of_that_in_memory_mb": round(there)}
    if sys.platform == "win32":
        import psutil
        found = [m.rss for m in psutil.Process(pid).memory_maps(grouped=False) if m.path.endswith(name)]        # called rss, but it is the size
        return {"mapped_mb": round(sum(found) / MB), "places": len(found)}
    said = _vmmap("-w", pid)
    if said.returncode:
        return {"mapped_mb": None, "why": (said.stdout + said.stderr).strip()[-300:]}
    unit = {"K": 1 / 1024, "M": 1, "G": 1024}
    for line in said.stdout.splitlines():
        if name in line and (sizes := re.search(r"\[\s*([\d.]+)([KMG])\s+([\d.]+)([KMG])", line)):
            size, there = size + float(sizes[1]) * unit[sizes[2]], there + float(sizes[3]) * unit[sizes[4]]
    return {"mapped_mb": round(size), "of_that_in_memory_mb": round(there)}


def kinds(pid: int) -> list[str]:
    """macOS: what the memory of the program is made of, the lines of `vmmap -summary` with 10 MB or more in memory."""
    if sys.platform != "darwin":
        return []
    said = _vmmap("-summary", pid)
    rows = [" ".join(x.split()) for x in said.stdout.splitlines()]
    return [x for x in rows if (m := re.match(r"\D+ [\d.]+[KMG] ([\d.]+)([KMG]) ", x)) and float(m[1]) * {"K": 1 / 1024, "M": 1, "G": 1024}[m[2]] >= 10]
