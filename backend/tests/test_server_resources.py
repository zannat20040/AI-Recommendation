from pathlib import Path

import pytest

from app.services import server_resources

_SAMPLE_MEMINFO = """MemTotal:       16384000 kB
MemFree:         2048000 kB
MemAvailable:    8192000 kB
Buffers:          512000 kB
"""


def test_get_server_resources_parses_real_meminfo_shape(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    meminfo = tmp_path / "meminfo"
    meminfo.write_text(_SAMPLE_MEMINFO)
    monkeypatch.setattr(server_resources, "_MEMINFO_PATH", meminfo)

    resources = server_resources.get_server_resources()

    assert resources.memory_total_gb == pytest.approx(16384000 / 1024 / 1024, rel=1e-3)
    # MemAvailable, not MemFree -- includes reclaimable cache, the real
    # "could a new process actually get this much" number.
    assert resources.memory_available_gb == pytest.approx(8192000 / 1024 / 1024, rel=1e-3)
    assert resources.disk_total_gb > 0
    assert resources.disk_free_gb > 0


def test_get_server_resources_degrades_gracefully_without_proc_meminfo(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Windows dev machines (and any non-Linux host) have no /proc/meminfo
    at all -- this must return None fields, never raise, so a local dev
    check of this endpoint doesn't 500."""
    monkeypatch.setattr(server_resources, "_MEMINFO_PATH", tmp_path / "does-not-exist")

    resources = server_resources.get_server_resources()

    assert resources.memory_total_gb is None
    assert resources.memory_available_gb is None
    assert resources.disk_total_gb > 0
