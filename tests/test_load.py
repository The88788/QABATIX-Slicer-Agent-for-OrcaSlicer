from qabatix_slicer.load import SystemLoad


def test_cpu_percent_from_proc_stat(tmp_path):
    stat = tmp_path / "stat"
    stat.write_text("cpu  100 0 100 800 0 0 0 0 0 0\n")
    load = SystemLoad(proc=tmp_path, cgroup=tmp_path / "none")
    assert load.cpu() is None  # первое измерение — не с чем сравнить
    stat.write_text("cpu  250 0 250 900 0 0 0 0 0 0\n")  # +300 занято, +100 простой
    assert load.cpu() == 75.0


def test_free_memory_min_of_host_and_cgroup(tmp_path):
    (tmp_path / "meminfo").write_text("MemTotal: 32000000 kB\nMemAvailable: 20480000 kB\n")
    cg = tmp_path / "cg"
    cg.mkdir()
    (cg / "memory.max").write_text(str(16 * 1024**3) + "\n")
    (cg / "memory.current").write_text(str(13 * 1024**3) + "\n")
    load = SystemLoad(proc=tmp_path, cgroup=cg)
    assert load.free_mb() == 3072
    (cg / "memory.max").write_text("max\n")
    assert load.free_mb() == 20000


def test_unknown_when_no_proc(tmp_path):
    load = SystemLoad(proc=tmp_path / "nothing", cgroup=tmp_path / "nothing")
    assert load() == (None, None)
