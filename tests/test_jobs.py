import hashlib
import io
import json
import shutil
import zipfile
from dataclasses import replace

import pytest

import fake_3mf
import fake_input
from fake_profiles import KOBRA, build as build_profiles
from qabatix_slicer.config import Config
from qabatix_slicer.errors import JobError, QueueFull, SliceError
from qabatix_slicer.jobs import JobParams, JobStore
from qabatix_slicer.profiles import ProfileLibrary
from qabatix_slicer.slicer import SliceOutput

MODEL = b"PK\x03\x04 model"
PARAMS = JobParams(machine=KOBRA, process=f"0.20mm Standard @{KOBRA}", filaments=[f"Anycubic PLA @{KOBRA}"])


class Clock:
    def __init__(self):
        self.now = 1_800_000_000.0

    def __call__(self):
        return self.now


@pytest.fixture
def env(tmp_path):
    cfg = Config(api_key_sha256="0" * 64, work_dir=tmp_path / "work", max_queue=2, result_ttl_hours=1, max_input_mb=1)
    lib = ProfileLibrary(build_profiles(tmp_path / "profiles"))
    clock = Clock()
    calls = []

    def fake_slice(c, req):
        calls.append(req)
        out = req.out_dir / "result.gcode.3mf"
        fake_3mf.build(out)
        return SliceOutput(out, "готово")

    def fake_inspect(c, path):
        return [{"name": "Ёлка.stl", "size_mm": [80.0, 80.0, 120.0], "copies": 1},
                {"name": "Звезда", "size_mm": [30.0, 30.0, 5.0], "copies": 2},
                {"name": "Кубик", "size_mm": [20.0, 20.0, 20.0], "copies": 2}]

    def make(slice_fn=fake_slice, inspect_fn=fake_inspect, **kw):
        return JobStore(replace(cfg, **kw), lib, slice_fn=slice_fn, inspect_fn=inspect_fn, clock=clock)

    return make, clock, calls, tmp_path


def create(store, body=MODEL, params=PARAMS, key=None, sha=None):
    return store.create(params, io.BytesIO(body), len(body), sha256=sha, idempotency_key=key)


def test_create_queues_job(env):
    make, *_ = env
    store = make()
    job = create(store)
    assert len(job["job_id"]) == 32
    assert job["status"] == "queued"
    assert store.get(job["job_id"])["status"] == "queued"


def test_run_next_slices_and_stores_result(env):
    make, _, calls, _ = env
    store = make()
    job = create(store)
    assert store.run_next() is True
    rec = store.get(job["job_id"])
    assert rec["status"] == "done"
    assert rec["result"]["seconds"] == 4200
    assert rec["result"]["plates"][0]["objects"][0]["name"] == "Кубик"
    assert rec["log_tail"] == "готово"
    assert store.result_path(job["job_id"]).is_file()
    req = calls[0]
    assert json.loads(req.machine.read_text(encoding="utf-8"))["gcode_flavor"] == "klipper"
    assert len(req.filaments) == 1
    assert store.run_next() is False  # очередь пуста


def test_overrides_reach_process_profile(env):
    make, _, calls, _ = env
    store = make()
    create(store, params=replace(PARAMS, overrides={"sparse_infill_density": "25%"}))
    store.run_next()
    assert json.loads(calls[0].process.read_text(encoding="utf-8"))["sparse_infill_density"] == "25%"


def test_bad_profile_rejected_before_queue(env):
    make, _, _, tmp = env
    store = make()
    with pytest.raises(JobError, match="Неизвестный профиль печати"):
        create(store, params=replace(PARAMS, process="нет такого"))
    assert list((tmp / "work" / "jobs").iterdir()) == []


def test_not_3mf_rejected(env):
    make, *_ = env
    with pytest.raises(JobError, match="3MF"):
        create(make(), body=b"solid cube")


def test_too_large_rejected(env):
    make, *_ = env
    with pytest.raises(JobError, match="больше 1 МБ"):
        create(make(), body=MODEL + b"x" * (1024 * 1024))


def test_sha_mismatch_rejected(env):
    make, *_ = env
    with pytest.raises(JobError, match="Контрольная сумма"):
        create(make(), sha="0" * 64)


def test_sha_match_accepted(env):
    make, *_ = env
    assert create(make(), sha=hashlib.sha256(MODEL).hexdigest().upper())["status"] == "queued"


def test_idempotency_key_returns_same_job(env):
    make, *_ = env
    store = make()
    a = create(store, key="crm-42")
    b = create(store, key="crm-42")
    assert a["job_id"] == b["job_id"]
    assert len(store.list_ids()) == 1


def test_queue_limit(env):
    make, *_ = env
    store = make()
    create(store)
    create(store)
    with pytest.raises(QueueFull):
        create(store)


def test_slice_error_marks_failed(env):
    make, *_ = env

    def broken(c, req):
        raise SliceError("Слайсер завершился с ошибкой (код 1).", "хвост")

    store = make(slice_fn=broken)
    job = create(store)
    store.run_next()
    rec = store.get(job["job_id"])
    assert rec["status"] == "failed"
    assert rec["error"] == "Слайсер завершился с ошибкой (код 1)."
    assert rec["log_tail"] == "хвост"
    assert "result" not in rec or rec["result"] is None


def test_unexpected_crash_marks_failed(env):
    make, *_ = env

    def crash(c, req):
        raise RuntimeError("boom")

    store = make(slice_fn=crash)
    job = create(store)
    store.run_next()
    assert store.get(job["job_id"])["status"] == "failed"


def test_unreadable_result_is_done_with_warning(env):
    make, *_ = env

    def junk(c, req):
        out = req.out_dir / "result.gcode.3mf"
        out.write_bytes(b"junk")
        return SliceOutput(out, "")

    store = make(slice_fn=junk)
    job = create(store)
    store.run_next()
    rec = store.get(job["job_id"])
    assert rec["status"] == "done"
    assert "повреждён" in rec["result"]["warning"]


def test_restart_requeues_unfinished(env):
    make, *_ = env
    store = make()
    job = create(store)
    rec_path = store.root / job["job_id"] / "job.json"
    rec = json.loads(rec_path.read_text(encoding="utf-8"))
    rec["status"] = "slicing"  # агент упал во время нарезки
    rec_path.write_text(json.dumps(rec), encoding="utf-8")
    store2 = make()
    assert store2.get(job["job_id"])["status"] == "queued"
    assert store2.run_next() is True
    assert store2.get(job["job_id"])["status"] == "done"


def test_restart_keeps_idempotency(env):
    make, *_ = env
    a = create(make(), key="crm-7")
    assert create(make(), key="crm-7")["job_id"] == a["job_id"]


def test_delete(env):
    make, *_ = env
    store = make()
    job = create(store)
    store.run_next()
    store.delete(job["job_id"])
    assert store.get(job["job_id"]) is None


def test_cleanup_after_ttl(env):
    make, clock, *_ = env
    store = make()
    job = create(store)
    store.run_next()
    clock.now += 3599
    store.cleanup()
    assert store.get(job["job_id"]) is not None
    clock.now += 2
    store.cleanup()
    assert store.get(job["job_id"]) is None


def test_bad_job_id_is_none(env):
    make, *_ = env
    store = make()
    assert store.get("../../etc") is None
    assert store.get("0" * 32) is None


def test_corrupt_record_is_skipped_on_start(env):
    make, *_ = env
    store = make()
    job = create(store)
    (store.root / job["job_id"] / "job.json").write_text("{", encoding="utf-8")
    assert make().get(job["job_id"]) is None


def test_plate_number_passed(env):
    make, _, calls, _ = env
    store = make()
    create(store, params=replace(PARAMS, plate=2))
    store.run_next()
    assert calls[0].plate == 2


def test_stl_accepted_and_passed_to_slicer(env):
    import fake_stl
    make, _, calls, tmp = env
    store = make()
    job = create(store, body=fake_stl.binary(2))
    assert store.get(job["job_id"])["format"] == "stl"
    assert store.run_next()
    assert calls[-1].input_path.name == "input.stl"
    assert store.get(job["job_id"])["status"] == "done"


def test_stl_needs_one_filament(env):
    import fake_stl
    make, *_ = env
    params = replace(PARAMS, filaments=[f"Anycubic PLA @{KOBRA}", f"Anycubic PLA @{KOBRA}"])
    with pytest.raises(JobError, match="один пластик"):
        create(make(), body=fake_stl.binary(2), params=params)


def test_unknown_format_message(env):
    make, *_ = env
    with pytest.raises(JobError, match="3MF или STL"):
        create(make(), body=b"\x00" * 50)



# --- 0.3.0: просмотр файла, выбор моделей, картинки ---

def _project_bytes(tmp):
    import fake_input
    return fake_input.project(tmp / "src-project.3mf").read_bytes()


def _plain_bytes(tmp):
    import fake_input
    return fake_input.plain(tmp / "src-plain.3mf").read_bytes()


def test_inspect_job(env):
    make, _, calls, tmp = env
    store = make()
    job = store.create(None, io.BytesIO(_project_bytes(tmp)), len(_project_bytes(tmp)), kind="inspect")
    assert job["kind"] == "inspect" and job["format"] == "3mf"
    assert store.run_next()
    rec = store.get(job["job_id"])
    assert rec["status"] == "done" and calls == []  # без нарезки
    r = rec["result"]
    assert r["format"] == "3mf" and r["kind"] == "project"
    assert r["plates"] == [{"index": 1, "name": "Большие", "preview": True}, {"index": 2, "name": "", "preview": False}]
    assert r["objects"][0] == {"id": 176, "name": "Ёлка.stl", "plate": 1, "copy": 0, "slots": [1, 2],
                               "size_mm": [80.0, 80.0, 120.0], "pos": [0.05, 0.05]}
    assert r["objects"][2]["size_mm"] == [30.0, 30.0, 5.0] and r["objects"][2]["pos"] == [0.85, 0.05]
    assert r["objects"][3] == {"id": 187, "name": "Ствол", "plate": 2, "copy": 0, "slots": [3], "size_mm": None, "pos": None}
    assert "warning" not in r


def test_inspect_sizes_failure_is_warning(env):
    make, _, _, tmp = env

    def broken(c, path):
        raise SliceError("Просмотр файла не удался: нехватка памяти.", "")

    store = make(inspect_fn=broken)
    body = _project_bytes(tmp)
    job = store.create(None, io.BytesIO(body), len(body), kind="inspect")
    store.run_next()
    r = store.get(job["job_id"])["result"]
    assert store.get(job["job_id"])["status"] == "done"
    assert r["objects"][0]["size_mm"] is None
    assert "нехватка памяти" in r["warning"]


def test_previews(env):
    make, _, _, tmp = env
    store = make()
    body = _project_bytes(tmp)
    job = store.create(None, io.BytesIO(body), len(body), kind="inspect")
    assert store.preview(job["job_id"], 1, "plate") is None  # ещё не готово
    store.run_next()
    assert store.preview(job["job_id"], 1, "plate") == b"\x89PNG plate 1"
    assert store.preview(job["job_id"], 1, "top") == b"\x89PNG top 1"
    assert store.preview(job["job_id"], 2, "plate") is None


def test_slice_selected_objects_of_project(env):
    make, _, calls, tmp = env
    store = make()
    body = _project_bytes(tmp)
    job = store.create(replace(PARAMS, objects=[199, 198]), io.BytesIO(body), len(body))
    store.run_next()
    assert calls[-1].skip_objects == (176,)
    assert calls[-1].plate == 1
    assert store.get(job["job_id"])["status"] == "done"


def test_slice_selected_objects_of_plain_file(env):
    from qabatix_slicer.model3mf import describe
    make, _, calls, tmp = env
    store = make()
    body = _plain_bytes(tmp)
    job = store.create(replace(PARAMS, objects=[2]), io.BytesIO(body), len(body))
    store.run_next()
    assert calls[-1].skip_objects == ()
    assert [o["name"] for o in describe(calls[-1].input_path, "3mf")["objects"]] == ["Шар"]
    assert store.get(job["job_id"])["status"] == "done"


def test_selected_objects_errors(env):
    make, *_, tmp = env
    store = make()
    body = _project_bytes(tmp)
    with pytest.raises(JobError, match="Нет модели"):
        store.create(replace(PARAMS, objects=[5]), io.BytesIO(body), len(body))
    with pytest.raises(JobError, match="разных столах"):
        store.create(replace(PARAMS, objects=[176, 187]), io.BytesIO(body), len(body))
    with pytest.raises(JobError, match="не на столе 2"):
        store.create(replace(PARAMS, objects=[176], plate=2), io.BytesIO(body), len(body))
    assert store.list_ids() == []


def test_slice_result_has_sizes(env):
    make, _, _, tmp = env

    def exact_slice(c, req):
        out = req.out_dir / "result.gcode.3mf"
        fake_3mf.build_exact(out)
        return SliceOutput(out, "готово")

    store = make(slice_fn=exact_slice)
    job = create(store)
    store.run_next()
    objects = store.get(job["job_id"])["result"]["plates"][0]["objects"]
    assert [(o["name"], o["size_mm"]) for o in objects] == [("Кубик", [20.0, 20.0, 20.0]), ("Кубик", [20.0, 20.0, 20.0]), ("Шар", None)]


def test_plain_file_result_keeps_inspect_ids(env):
    make, _, _, tmp = env

    def exact_slice(c, req):
        out = req.out_dir / "result.gcode.3mf"
        fake_3mf.build_exact(out)  # у слайсера свои номера: 8, 9, 12
        return SliceOutput(out, "готово")

    store = make(slice_fn=exact_slice)
    body = _plain_bytes(tmp)
    job = store.create(replace(PARAMS, objects=[2, 3]), io.BytesIO(body), len(body))
    store.run_next()
    objects = store.get(job["job_id"])["result"]["plates"][0]["objects"]
    # во входном файле после выбора: Шар (номер 2), Кубик копия 0 (номер 3)
    assert [(o["name"], o["copy"], o["id"]) for o in objects] == [("Кубик", 0, 3), ("Кубик", 1, None), ("Шар", 0, 2)]


def test_stl_result_id_is_1(env):
    import fake_stl
    make, _, _, tmp = env

    def one_object(c, req):
        out = req.out_dir / "result.gcode.3mf"
        fake_3mf.build_exact(out)
        return SliceOutput(out, "готово")

    store = make(slice_fn=one_object)
    job = create(store, body=fake_stl.binary(2))
    store.run_next()
    ids = [o["id"] for o in store.get(job["job_id"])["result"]["plates"][0]["objects"]]
    assert ids == [1, 1, 1]  # у STL одна модель — номер 1


def test_create_cleans_rejected_settings_inside_3mf(env):
    make, clock, calls, tmp_path = env
    store = make()
    src = fake_input.project(tmp_path / "kobra.3mf")
    with zipfile.ZipFile(src, "a") as z:
        z.writestr("Metadata/project_settings.config", '{"retraction_distances_when_cut": ["0"], "a": "1"}')
    body = src.read_bytes()
    job = create(store, body=body, sha=hashlib.sha256(body).hexdigest())  # сумма сверяется с присланным файлом
    with zipfile.ZipFile(store.root / job["job_id"] / "input.3mf") as z:
        assert z.read("Metadata/project_settings.config").decode().count("retraction") == 0


def test_sizes_are_read_without_project_settings(env):
    make, clock, calls, tmp_path = env
    seen = []

    def inspect_fn(c, path):
        with zipfile.ZipFile(path) as z:
            seen.append((path.name, "Metadata/project_settings.config" in z.namelist()))
        return []

    store = make(inspect_fn=inspect_fn)
    src = fake_input.project(tmp_path / "kobra.3mf")
    with zipfile.ZipFile(src, "a") as z:
        z.writestr("Metadata/project_settings.config", '{"a": "1"}')
    body = src.read_bytes()
    job = store.create(None, io.BytesIO(body), len(body), kind="inspect")
    store.run_next()
    folder = store.root / job["job_id"]
    assert store.get(job["job_id"])["status"] == "done"
    assert seen == [("input.3mf", False)]
    assert not (folder / "sizes").exists()
    with zipfile.ZipFile(folder / "input.3mf") as z:
        assert "Metadata/project_settings.config" in z.namelist()  # исходный файл не тронут


def test_queue_position(env):
    make, clock, calls, tmp_path = env
    store = make()
    first = create(store)["job_id"]
    clock.now += 1
    second = create(store)["job_id"]
    assert store.get(first)["ahead"] == 0
    assert store.get(second)["ahead"] == 1
    store.run_next()
    assert "ahead" not in store.get(first)
    assert store.get(second)["ahead"] == 0


def test_stage_while_running(env):
    make, clock, calls, tmp_path = env
    seen = []

    def slice_fn(c, req):
        seen.append(store.get(job)["stage"])
        fake_3mf.build_exact(req.out_dir / "result.gcode.3mf")
        return SliceOutput(req.out_dir / "result.gcode.3mf", "")

    def inspect_fn(c, path):
        seen.append(store.get(job)["stage"])
        return []

    store = make(slice_fn=slice_fn, inspect_fn=inspect_fn)
    job = create(store)["job_id"]
    store.run_next()
    assert seen == ["slice", "analyze"]
    assert store.get(job)["status"] == "done" and "stage" not in store.get(job)


def test_progress_while_slicing(env):
    make, clock, calls, tmp_path = env
    seen = []

    def slice_fn(c, req):
        seen.append(store.get(job).get("progress"))
        for percent in (12, 57, 40):
            req.progress(percent)
            seen.append(store.get(job)["progress"])
        fake_3mf.build_exact(req.out_dir / "result.gcode.3mf")
        return SliceOutput(req.out_dir / "result.gcode.3mf", "")

    def inspect_fn(c, path):
        seen.append(store.get(job).get("progress"))
        return []

    store = make(slice_fn=slice_fn, inspect_fn=inspect_fn)
    job = create(store)["job_id"]
    store.run_next()
    assert seen == [None, 12, 57, 57, None]
    assert "progress" not in store.get(job)
    second = create(store)["job_id"]  # у следующего задания процент начинается заново
    seen.clear()
    job = second
    store.run_next()
    assert seen[0] is None


# --- 0.4.0: несколько заданий одновременно; 0.5.0: по нагрузке, быстрые просмотры, повтор ---

import threading
import time


def wait_for(cond, seconds=10):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def run_store(store):
    """Запустить потоки агента; вернуть функцию остановки."""
    stop = threading.Event()
    threads = store.start(stop)

    def halt():
        stop.set()
        store.wake.set()
        for t in threads:
            t.join(timeout=10)
        assert not any(t.is_alive() for t in threads)
    return halt


def blocking_slice(gate, started):
    def slice_fn(c, req):
        started.append(req.out_dir.parent.name)
        assert gate.wait(10)
        out = req.out_dir / "result.gcode.3mf"
        fake_3mf.build(out)
        return SliceOutput(out, "")
    return slice_fn


def test_worker_config_single_lane_unchanged(env):
    from qabatix_slicer.jobs import worker_config
    make, *_ = env
    store = make(inspect_lane=False)
    assert worker_config(store.cfg, 0) == store.cfg


def test_worker_config_own_display_and_home(env):
    from qabatix_slicer.jobs import worker_config
    make, *_ = env
    store = make(workers=2)
    first, second = worker_config(store.cfg, 0), worker_config(store.cfg, 1)
    assert first.slicer_command[:3] == ["xvfb-run", "-n", "100"]
    assert second.slicer_command[:3] == ["xvfb-run", "-n", "101"]
    assert first.slicer_command[3:] == second.slicer_command[3:] == ["/opt/orcaslicer/AppRun"]
    assert first.slicer_home != second.slicer_home
    assert first.slicer_home.parent == second.slicer_home.parent == store.cfg.work_dir / "home"


def test_two_workers_slice_at_the_same_time(env):
    make, clock, calls, tmp_path = env
    both = threading.Barrier(2, timeout=10)
    seen = {}

    def slice_fn(c, req):
        both.wait()  # оба задания должны резаться одновременно, иначе тест упадёт по таймауту
        job = req.out_dir.parent.name
        req.progress(10 if job == first else 70)
        seen[job] = (store.get(job)["stage"], store.get(job)["progress"], c.slicer_home)
        both.wait()
        out = req.out_dir / "result.gcode.3mf"
        fake_3mf.build(out)
        return SliceOutput(out, "")

    store = make(slice_fn=slice_fn, workers=2)
    first = create(store)["job_id"]
    clock.now += 1
    second = create(store)["job_id"]
    halt = run_store(store)
    assert wait_for(lambda: all(store.get(j)["status"] == "done" for j in (first, second)))
    halt()
    assert seen[first][:2] == ("slice", 10) and seen[second][:2] == ("slice", 70)
    assert seen[first][2] != seen[second][2]


def test_fixed_workers_limit(env):
    make, clock, *_ = env
    gate, started = threading.Event(), []
    store = make(slice_fn=blocking_slice(gate, started), workers=2, max_queue=10)
    ids = []
    for _ in range(3):
        ids.append(create(store)["job_id"])
        clock.now += 1
    halt = run_store(store)
    assert wait_for(lambda: len(started) == 2)
    time.sleep(0.3)
    assert len(started) == 2 and store.get(ids[2])["status"] == "queued" and store.get(ids[2])["ahead"] == 2
    gate.set()
    assert wait_for(lambda: all(store.get(j)["status"] == "done" for j in ids))
    halt()


def test_inspect_does_not_wait_for_slicing(env):
    make, clock, _, tmp = env
    gate, started = threading.Event(), []
    store = make(slice_fn=blocking_slice(gate, started), workers=1, max_queue=10)
    slow = create(store)["job_id"]
    clock.now += 1
    body = _project_bytes(tmp)
    look = store.create(None, io.BytesIO(body), len(body), kind="inspect")["job_id"]
    halt = run_store(store)
    assert wait_for(lambda: store.get(look)["status"] == "done")
    assert store.get(slow)["status"] == "slicing"
    gate.set()
    assert wait_for(lambda: store.get(slow)["status"] == "done")
    halt()


def test_inspect_ahead_counts_only_inspects(env):
    make, clock, _, tmp = env
    store = make(max_queue=10)
    create(store)
    clock.now += 1
    body = _project_bytes(tmp)
    look = store.create(None, io.BytesIO(body), len(body), kind="inspect")["job_id"]
    assert store.get(look)["ahead"] == 0


def test_inspect_lane_off_shares_queue(env):
    make, clock, _, tmp = env
    gate, started = threading.Event(), []
    store = make(slice_fn=blocking_slice(gate, started), inspect_lane=False, max_queue=10)
    slow = create(store)["job_id"]
    clock.now += 1
    body = _project_bytes(tmp)
    look = store.create(None, io.BytesIO(body), len(body), kind="inspect")["job_id"]
    halt = run_store(store)
    assert wait_for(lambda: started)
    time.sleep(0.3)
    assert store.get(look)["status"] == "queued"
    gate.set()
    assert wait_for(lambda: store.get(look)["status"] == "done")
    halt()


class FakeLoad:
    def __init__(self, cpu=10.0, free_mb=8000):
        self.cpu, self.free_mb = cpu, free_mb

    def __call__(self):
        return self.cpu, self.free_mb


def test_can_start_rules():
    from qabatix_slicer.jobs import can_start
    cfg = Config(api_key_sha256="0" * 64, workers=8, auto_workers=True, cpu_limit_percent=80, min_free_memory_mb=2000)
    assert can_start(cfg, running=0, cpu=99, free_mb=10)  # одно задание режется всегда
    assert can_start(cfg, running=3, cpu=50, free_mb=5000)
    assert not can_start(cfg, running=3, cpu=85, free_mb=5000)
    assert not can_start(cfg, running=3, cpu=50, free_mb=1500)
    assert not can_start(cfg, running=8, cpu=1, free_mb=99999)  # потолок workers
    assert can_start(cfg, running=3, cpu=None, free_mb=None)  # нагрузка неизвестна — как без auto
    fixed = Config(api_key_sha256="0" * 64, workers=2)
    assert can_start(fixed, running=1, cpu=99, free_mb=1)
    assert not can_start(fixed, running=2, cpu=1, free_mb=99999)


def test_auto_workers_follow_load(env):
    make, clock, *_ = env
    gate, started = threading.Event(), []
    load = FakeLoad(cpu=95)
    store = make(slice_fn=blocking_slice(gate, started), workers=4, auto_workers=True, max_queue=10)
    store.load_fn = load
    store.ramp_seconds = 0
    for _ in range(4):
        create(store)
        clock.now += 1
    halt = run_store(store)
    assert wait_for(lambda: len(started) == 1)
    time.sleep(0.3)
    assert len(started) == 1  # процессор занят — второе не начинается
    load.cpu = 30
    store.wake.set()
    assert wait_for(lambda: len(started) == 4)  # процессор свободен — до потолка workers
    gate.set()
    assert wait_for(lambda: store.queue_size() == 0)
    halt()


def killed(c, req):
    raise SliceError("Слайсер завершился с ошибкой (код -9).", "", code=-9)


def test_killed_job_retried_alone(env):
    make, *_ = env
    attempts = []

    def slice_fn(c, req):
        attempts.append(1)
        if len(attempts) == 1:
            return killed(c, req)
        out = req.out_dir / "result.gcode.3mf"
        fake_3mf.build(out)
        return SliceOutput(out, "")

    store = make(slice_fn=slice_fn)
    job = create(store)["job_id"]
    assert store.run_next()
    rec = store.get(job)
    assert rec["status"] == "queued"
    assert store.records[job]["solo"] is True and store.records[job]["attempts"] == 1
    assert store.run_next()
    assert store.get(job)["status"] == "done" and len(attempts) == 2


def test_killed_twice_fails_with_memory_hint(env):
    make, *_ = env
    store = make(slice_fn=killed)
    job = create(store)["job_id"]
    store.run_next()
    store.run_next()
    rec = store.get(job)
    assert rec["status"] == "failed" and "памят" in rec["error"]


def test_solo_job_waits_for_others(env):
    from qabatix_slicer.jobs import can_start_job
    cfg = Config(api_key_sha256="0" * 64, workers=4)
    assert can_start_job(cfg, {"solo": True}, running=0, solo_running=False, cpu=None, free_mb=None)
    assert not can_start_job(cfg, {"solo": True}, running=1, solo_running=False, cpu=None, free_mb=None)
    assert not can_start_job(cfg, {}, running=1, solo_running=True, cpu=None, free_mb=None)
    assert can_start_job(cfg, {}, running=1, solo_running=False, cpu=None, free_mb=None)


def test_auto_next_job_starts_at_once_when_previous_finished(env):
    make, clock, calls, _ = env
    store = make(workers=4, auto_workers=True, max_queue=10)
    store.load_fn = FakeLoad(cpu=99)
    store.ramp_seconds = 30  # пауза на разгон не должна держать очередь, если заданий в работе нет
    ids = []
    for _ in range(3):
        ids.append(create(store)["job_id"])
        clock.now += 1
    halt = run_store(store)
    assert wait_for(lambda: all(store.get(j)["status"] == "done" for j in ids), seconds=5)
    halt()


# --- 0.5.1: причина ошибки отдельными полями, лишние профили пластика ---

def test_failure_is_public_and_survives_restart(env):
    make, *_ = env
    failure = {"exit_code": 205, "slicer_code": -51, "signal": None, "reason": "outside", "plate": 1}

    def broken(c, req):
        raise SliceError("Слайсер завершился с ошибкой (код 205).", "хвост", code=205, failure=failure)

    store = make(slice_fn=broken)
    job = create(store)["job_id"]
    store.run_next()
    rec = store.get(job)
    assert rec["failure"] == failure
    assert (rec["error"], rec["log_tail"]) == ("Слайсер завершился с ошибкой (код 205).", "хвост")
    assert make().get(job)["failure"] == failure


def test_no_failure_field_without_slicer_exit(env):
    make, *_ = env

    def broken(c, req):
        raise SliceError("Нарезка не уложилась в 15 мин и остановлена.")

    store = make(slice_fn=broken)
    job = create(store)["job_id"]
    store.run_next()
    assert "failure" not in store.get(job)


def _colored(tmp_path, colors):
    src = fake_input.project(tmp_path / "colors.3mf")
    with zipfile.ZipFile(src, "a") as z:
        z.writestr("Metadata/project_settings.config", json.dumps({"filament_colour": colors}))
    return src.read_bytes()


@pytest.mark.parametrize("count", [3, 5])
def test_profiles_up_to_color_count_accepted(env, count):
    make, _, _, tmp_path = env
    params = replace(PARAMS, filaments=PARAMS.filaments * count)
    assert create(make(), body=_colored(tmp_path, ["#FFFFFF"] * 5), params=params)["status"] == "queued"


@pytest.mark.parametrize("colors, count, text", [
    (5, 7, "В файле 5 цветов, а профилей пластика 7."), (1, 2, "В файле 1 цвет, а профилей пластика 2."),
    (3, 4, "В файле 3 цвета, а профилей пластика 4.")])
def test_extra_profiles_rejected(env, colors, count, text):
    make, _, _, tmp_path = env
    store = make()
    with pytest.raises(JobError) as e:
        create(store, body=_colored(tmp_path, ["#FFFFFF"] * colors), params=replace(PARAMS, filaments=PARAMS.filaments * count))
    assert str(e.value) == text
    assert store.list_ids() == [] and list(store.root.iterdir()) == []


@pytest.mark.parametrize("colors", [None, [], "#FFFFFF"])
def test_unknown_color_count_is_not_checked(env, colors):
    make, _, _, tmp_path = env
    params = replace(PARAMS, filaments=PARAMS.filaments * 7)
    assert create(make(), body=_colored(tmp_path, colors), params=params)["status"] == "queued"
