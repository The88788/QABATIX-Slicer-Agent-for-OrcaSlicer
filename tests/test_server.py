import hashlib
import threading
from dataclasses import replace

import httpx
import pytest

import fake_3mf
from fake_profiles import KOBRA, build as build_profiles
from qabatix_slicer.config import Config
from qabatix_slicer.jobs import JobStore
from qabatix_slicer.profiles import ProfileLibrary
from qabatix_slicer.server import make_server
from qabatix_slicer.slicer import SliceOutput

KEY = "qsl_" + "c" * 64
MODEL = b"PK\x03\x04 model"
JOB = {"machine": KOBRA, "process": f"0.20mm Standard @{KOBRA}", "filament": [f"Anycubic PLA @{KOBRA}", "Generic PETG @System"]}


def fake_slice(c, req):
    out = req.out_dir / "result.gcode.3mf"
    fake_3mf.build(out)
    return SliceOutput(out, "готово")


@pytest.fixture
def api(tmp_path):
    cfg = Config(api_key_sha256=hashlib.sha256(KEY.encode()).hexdigest(), listen_host="127.0.0.1", listen_port=1,
                 work_dir=tmp_path / "work", max_input_mb=1, max_queue=3)
    cfg = replace(cfg, listen_port=0)
    lib = ProfileLibrary(build_profiles(tmp_path / "profiles"))
    store = JobStore(cfg, lib, slice_fn=fake_slice, inspect_fn=lambda c, p: [{"name": "Звезда", "size_mm": [30.0, 30.0, 5.0], "copies": 2}])
    server = make_server(cfg, store, lib, slicer_version="OrcaSlicer 2.5.3")
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    client = httpx.Client(base_url=base, headers={"Authorization": f"Bearer {KEY}"}, timeout=10)
    yield client, store, base
    client.close()
    server.shutdown()
    server.server_close()


def post_job(client, body=MODEL, params=None, headers=None):
    return client.post("/v1/jobs", params=params or JOB, content=body,
                       headers={"Content-Type": "application/octet-stream", **(headers or {})})


def test_health_without_key(api):
    _, _, base = api
    r = httpx.get(base + "/health")
    assert r.status_code == 200 and r.json() == {"ok": True}


def test_v1_requires_key(api):
    _, _, base = api
    assert httpx.get(base + "/v1/info").status_code == 401
    r = httpx.get(base + "/v1/info", headers={"Authorization": "Bearer qsl_wrong"})
    assert r.status_code == 401
    assert "ключ" in r.json()["error"].lower()


def test_post_without_key_does_not_accept_file(api):
    _, store, base = api
    r = httpx.post(base + "/v1/jobs", params=JOB, content=MODEL)
    assert r.status_code == 401
    assert store.list_ids() == []


def test_info(api):
    client, *_ = api
    data = client.get("/v1/info").json()
    assert data["agent"] == "0.5.1"
    assert data["slicer"] == "OrcaSlicer 2.5.3"
    assert data["queue"] == 0
    assert data["limits"] == {"max_queue": 3, "workers": 1, "auto_workers": False, "inspect_lane": True}
    assert data["profiles"] == {"machines": 2, "processes": 5, "filaments": 3}


def test_profiles_list_and_for_machine(api):
    client, *_ = api
    machines = client.get("/v1/profiles").json()["machines"]
    assert [m["name"] for m in machines] == ["Anycubic Kobra 3 0.4 nozzle", KOBRA]
    data = client.get("/v1/profiles", params={"machine": KOBRA}).json()
    assert [p["name"] for p in data["processes"]] == [f"0.12mm Fine @{KOBRA}", f"0.20mm Standard @{KOBRA}", f"0.28mm Draft @{KOBRA}"]
    assert data["filaments"][0]["name"] == f"Anycubic PLA @{KOBRA}"


def test_profiles_unknown_machine(api):
    client, *_ = api
    r = client.get("/v1/profiles", params={"machine": "нет"})
    assert r.status_code == 404
    assert "Неизвестный принтер" in r.json()["error"]


def test_full_cycle(api):
    client, store, _ = api
    r = post_job(client, params={**JOB, "plate": "1", "override.sparse_infill_density": "20%"},
                 headers={"Idempotency-Key": "crm-1", "X-File-Sha256": hashlib.sha256(MODEL).hexdigest()})
    assert r.status_code == 202, r.text
    job_id = r.json()["job_id"]
    assert client.get(f"/v1/jobs/{job_id}").json()["status"] == "queued"
    assert client.get(f"/v1/jobs/{job_id}/file").status_code == 409
    store.run_next()
    data = client.get(f"/v1/jobs/{job_id}").json()
    assert data["status"] == "done"
    assert data["result"]["plates"][0]["slots"][0]["support_grams"] == 1.0
    f = client.get(f"/v1/jobs/{job_id}/file")
    assert f.status_code == 200
    assert f.content[:2] == b"PK"
    assert "result.gcode.3mf" in f.headers["content-disposition"]
    assert client.delete(f"/v1/jobs/{job_id}").json() == {"ok": True}
    assert client.get(f"/v1/jobs/{job_id}").status_code == 404


def test_repeat_with_same_key(api):
    client, *_ = api
    a = post_job(client, headers={"Idempotency-Key": "crm-5"}).json()["job_id"]
    b = post_job(client, headers={"Idempotency-Key": "crm-5"}).json()["job_id"]
    assert a == b


def test_bad_profile_is_400(api):
    client, *_ = api
    r = post_job(client, params={**JOB, "process": "0.20mm Standard @Anycubic Kobra 3"})
    assert r.status_code == 400
    assert "не подходит к принтеру" in r.json()["error"]


def test_missing_params_is_400(api):
    client, *_ = api
    r = post_job(client, params={"machine": KOBRA})
    assert r.status_code == 400
    assert "process" in r.json()["error"]


def test_bad_plate_is_400(api):
    client, *_ = api
    assert post_job(client, params={**JOB, "plate": "-1"}).status_code == 400
    assert post_job(client, params={**JOB, "plate": "abc"}).status_code == 400


def test_too_large_is_413(api):
    client, store, _ = api
    r = post_job(client, body=MODEL + b"x" * (1024 * 1024))
    assert r.status_code == 413
    assert store.list_ids() == []


def test_not_3mf_is_400(api):
    client, *_ = api
    r = post_job(client, body=b"solid cube")
    assert r.status_code == 400


def test_queue_full_is_503(api):
    client, *_ = api
    for _ in range(3):
        assert post_job(client).status_code == 202
    r = post_job(client)
    assert r.status_code == 503
    assert r.headers["retry-after"] == "60"


def test_unknown_job_404(api):
    client, *_ = api
    assert client.get("/v1/jobs/" + "a" * 32).status_code == 404
    assert client.get("/v1/jobs/../../etc/passwd").status_code == 404
    assert client.delete("/v1/jobs/" + "a" * 32).status_code == 404


def test_unknown_route_404(api):
    client, *_ = api
    assert client.get("/v1/nope").status_code == 404


def test_failed_job_reports_error(api):
    client, store, _ = api
    from qabatix_slicer.errors import SliceError

    def broken(c, req):
        raise SliceError("Нарезка не уложилась в 15 мин и остановлена.", "хвост")

    store.slice_fn = broken
    job_id = post_job(client).json()["job_id"]
    store.run_next()
    data = client.get(f"/v1/jobs/{job_id}").json()
    assert data["status"] == "failed"
    assert data["error"].startswith("Нарезка не уложилась")
    assert data["log_tail"] == "хвост"


def test_key_not_in_responses_or_logs(api, caplog):
    client, *_ = api
    caplog.set_level("DEBUG")
    client.get("/v1/info")
    post_job(client)
    assert KEY not in caplog.text


def test_stl_job_is_202(api):
    import fake_stl
    client, store, _ = api
    r = client.post("/v1/jobs", params={**JOB, "filament": [f"Anycubic PLA @{KOBRA}"]}, content=fake_stl.ascii_stl(),
                    headers={"Content-Type": "application/octet-stream"})
    assert r.status_code == 202
    assert r.json()["format"] == "stl"



def _project(tmp_path):
    import fake_input
    return fake_input.project(tmp_path / "p.3mf").read_bytes()


def test_inspect_cycle_and_previews(api, tmp_path):
    client, store, _ = api
    r = client.post("/v1/inspect", content=_project(tmp_path), headers={"Content-Type": "application/octet-stream"})
    assert r.status_code == 202
    job = r.json()
    assert job["kind"] == "inspect"
    assert client.get(f"/v1/jobs/{job['job_id']}/plates/1.png").status_code == 409  # ещё не готово
    store.run_next()
    data = client.get(f"/v1/jobs/{job['job_id']}").json()
    assert data["status"] == "done"
    assert [o["id"] for o in data["result"]["objects"]] == [176, 198, 199, 187]
    assert data["result"]["objects"][1]["size_mm"] == [30.0, 30.0, 5.0]
    img = client.get(f"/v1/jobs/{job['job_id']}/plates/1.png")
    assert img.status_code == 200 and img.headers["content-type"] == "image/png" and img.content == b"\x89PNG plate 1"
    assert client.get(f"/v1/jobs/{job['job_id']}/plates/1/top.png").content == b"\x89PNG top 1"
    assert client.get(f"/v1/jobs/{job['job_id']}/plates/2.png").status_code == 404


def test_inspect_rejects_junk(api):
    client, *_ = api
    r = client.post("/v1/inspect", content=b"\x00" * 50, headers={"Content-Type": "application/octet-stream"})
    assert r.status_code == 400


def test_job_with_objects(api, tmp_path):
    client, store, _ = api
    r = post_job(client, body=_project(tmp_path), params={**JOB, "objects": "198,199"})
    assert r.status_code == 202
    r = post_job(client, body=_project(tmp_path), params={**JOB, "objects": ["176", "187"]})
    assert r.status_code == 400 and "разных столах" in r.json()["error"]
    r = post_job(client, body=_project(tmp_path), params={**JOB, "objects": "abc"})
    assert r.status_code == 400 and "objects" in r.json()["error"]
