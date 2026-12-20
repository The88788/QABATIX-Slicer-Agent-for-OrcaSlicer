"""Нагрузка компьютера: занятость процессора и свободная память (для auto_workers)."""

from __future__ import annotations

from pathlib import Path


class SystemLoad:
    """Читает /proc и cgroup контейнера. Где их нет (не Linux), отвечает None — «неизвестно»."""

    def __init__(self, proc: Path = Path("/proc"), cgroup: Path = Path("/sys/fs/cgroup")) -> None:
        self.proc = proc
        self.cgroup = cgroup
        self._last: tuple[int, int] | None = None

    def __call__(self) -> tuple[float | None, int | None]:
        return self.cpu(), self.free_mb()

    def cpu(self) -> float | None:
        """Занятость всего процессора в процентах с прошлого измерения."""
        try:
            fields = (self.proc / "stat").read_text().splitlines()[0].split()
        except (OSError, IndexError):
            return None
        if not fields or fields[0] != "cpu":
            return None
        values = [int(v) for v in fields[1:9]]
        idle = values[3] + values[4]  # idle + iowait
        total = sum(values)
        last, self._last = self._last, (total, idle)
        if last is None or total <= last[0]:
            return None
        busy = (total - last[0]) - (idle - last[1])
        return round(100.0 * busy / (total - last[0]), 1)

    def free_mb(self) -> int | None:
        """Свободная память: меньшее из доступной в системе и остатка до лимита контейнера."""
        found = []
        try:
            for line in (self.proc / "meminfo").read_text().splitlines():
                if line.startswith("MemAvailable:"):
                    found.append(int(line.split()[1]) // 1024)
        except (OSError, ValueError, IndexError):
            pass
        try:
            limit = (self.cgroup / "memory.max").read_text().strip()
            if limit != "max":
                used = int((self.cgroup / "memory.current").read_text().strip())
                found.append(max(0, int(limit) - used) // (1024 * 1024))
        except (OSError, ValueError):
            pass
        return min(found) if found else None
