"""Real server RAM/disk headroom, read live from this exact process's own
container -- built so an admin without SSH or Dokploy dashboard access can
still answer "would self-hosting an embedding model fit on this server?"
from inside the admin panel itself (2026-10, see roadmap for the Pinecone
embedding-quota incident this question is part of).

Deliberately stdlib-only (/proc/meminfo + shutil.disk_usage), not psutil --
this is a one-off diagnostic, not worth a new dependency. Linux-only
(/proc/meminfo doesn't exist on Windows); production runs in Docker on
Linux, so this is never hit from a Windows dev machine in practice, but
still fails soft (None fields) rather than raising, so a local dev check
degrades gracefully instead of 500ing.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from pydantic import BaseModel

_MEMINFO_PATH = Path("/proc/meminfo")
_BYTES_PER_GB = 1024**3


class ServerResources(BaseModel):
    memory_total_gb: float | None
    memory_available_gb: float | None  # free + reclaimable cache -- what Linux
    # itself reports as actually usable by a new process right now, not just
    # "free" (which undercounts memory the OS would gladly hand back from
    # page cache under real pressure).
    disk_total_gb: float
    disk_free_gb: float


def _read_meminfo_gb() -> tuple[float | None, float | None]:
    if not _MEMINFO_PATH.exists():
        return None, None
    total_kb: int | None = None
    available_kb: int | None = None
    for line in _MEMINFO_PATH.read_text().splitlines():
        if line.startswith("MemTotal:"):
            total_kb = int(line.split()[1])
        elif line.startswith("MemAvailable:"):
            available_kb = int(line.split()[1])
        if total_kb is not None and available_kb is not None:
            break

    def to_gb(kb: int | None) -> float | None:
        return round(kb / 1024 / 1024, 2) if kb is not None else None

    return to_gb(total_kb), to_gb(available_kb)


def get_server_resources() -> ServerResources:
    memory_total_gb, memory_available_gb = _read_meminfo_gb()
    disk = shutil.disk_usage("/")
    return ServerResources(
        memory_total_gb=memory_total_gb,
        memory_available_gb=memory_available_gb,
        disk_total_gb=round(disk.total / _BYTES_PER_GB, 2),
        disk_free_gb=round(disk.free / _BYTES_PER_GB, 2),
    )
