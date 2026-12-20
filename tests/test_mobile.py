"""No user files, printer connections or live starts. Even 'direct' uses a test double."""
import asyncio
import base64
import io
import json
import os
import sqlite3
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest
from starlette.testclient import TestClient

from builders import CORE, _cube
from slicerbridge import printers
from slicerbridge.mobile.api import app
from slicerbridge.mobile.client import Client, mobile_mcp
from slicerbridge.mobile.model import geometry
from slicerbridge.mobile.queue import APPROVAL, LEASE, REVIEW, Queue, Rejected
from slicerbridge.mobile.slice import prepare, sha
from slicerbridge.mobile.worker import Device, cycle

TARGET = "bench-h2d"
KEY = "one-model-request"
REVIEWER, WORKER, AGENT = ("a" * 32, "b" * 32, "c" * 32)
PACKAGE = b"test toolpath"
SUMMARY = dict(package_sha256=sha(PACKAGE), preview="iVBORw0KGgo=", model_id="O1D", time="1m", grams=2.0)
READY = Device(TARGET, "verified-test", True, True, "H2D", "PLA", 0.4, "Textured PEI Plate")


def model(size=10, extra=False, unit="millimeter"):
    verts, faces = _cube(size)
    vertices = "".join(f'<vertex x="{x}" y="{y}" z="{z}" />' for x, y, z in verts)
    triangles = "".join(f'<triangle v1="{x}" v2="{y}" v3="{z}" />' for x, y, z in faces)
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as z:
        z.writestr("3D/3dmodel.model", f"""<model xmlns="{CORE}" unit="{unit}"><resources>
          <object id="1"><mesh><vertices>{vertices}</vertices><triangles>{triangles}</triangles></mesh></object>
          </resources><build><item objectid="1" transform="1 0 0 0 2 0 0 0 1 0 0 0"/></build></model>""")
        z.writestr("Metadata/project_settings.config", '{"machine_start_gcode":"untrusted"}')
        if extra:
            z.writestr("Metadata/plate_1.gcode", "untrusted")
    return data.getvalue()


def test_model_retains_transform_and_size_without_project_or_toolpaths():
    clean, size = geometry(model(), "3mf", True)
    assert b"untrusted" not in clean and size == [10, 10, 20]
    assert geometry(clean, "stl", False) == (clean, size)
    for bad in (model(float("nan")), model(360), model(extra=True), model(unit="inch")):
        with pytest.raises(ValueError):
            geometry(bad, "3mf", False)
    with pytest.raises(ValueError):
        geometry(clean[:-1], "stl", False)


@pytest.fixture
def queue(tmp_path):
    return Queue(tmp_path / "state.db")


def submit(q, key=KEY):
    return q.submit(key, b"model", "stl", "standard", "h2d", "PLA")["id"]


def stage(q, job):
    lease = q.claim()["lease"]
    for op in ("validating", "slicing"):
        q.action(job, op, lease=lease)
    result = q.action(job, "review", lease=lease, review=dict(SUMMARY, mode="direct", target=TARGET,
                                                              firmware="verified-test"))
    return lease, result["binding"]


def test_atomic_idempotency_and_lease_survive_restart(queue):
    with ThreadPoolExecutor(6) as pool:
        ids = list(pool.map(submit, [queue] * 6))
        assert len(set(ids)) == 1
        claims = list(pool.map(lambda q: q.claim(), [queue] * 6))
    assert sum(bool(c) for c in claims) == 1
    q = Queue(queue.database)
    assert submit(q) == ids[0] and not q.claim()
    with pytest.raises(Rejected, match="Key already used"):
        q.submit(KEY, b"changed", "stl", "standard", "h2d", "PLA")
    assert "lease" not in q.action(ids[0])
    assert q.action(ids[0], "cancel")["state"] == "canceled"
    with sqlite3.connect(q.database) as db:
        assert db.execute("SELECT model FROM jobs").fetchone()[0] is None
    with pytest.raises(Rejected):
        q.action(ids[0], "validating", lease=next(c["lease"] for c in claims if c))


def test_heartbeat_fences_old_worker_and_stale_approval(queue):
    now = 0
    queue.clock = lambda: now
    job = submit(queue)
    lease, old = stage(queue, job)
    now = LEASE - 1
    queue.action(job, "heartbeat", lease=lease)
    now += 2
    assert not queue.claim()
    now += LEASE
    lease2, binding = stage(queue, job)
    assert old != binding and lease != lease2
    with pytest.raises(Rejected):
        queue.action(job, "heartbeat", lease=lease)
    for key, ready in [(old, True), (binding, False), (binding, "true")]:
        with pytest.raises(Rejected):
            queue.action(job, "approve", binding=key, reviewed=True, bed_ready=ready)
    queue.action(job, "approve", binding=binding, reviewed=True, bed_ready=True)
    now += APPROVAL
    with pytest.raises(Rejected):
        queue.action(job, "begin", lease=lease2, binding=binding)
    assert queue.action(job)["events"][-1]["reason"] == "approval_expired"


def test_review_timeout_while_worker_online(queue):
    now = 0
    queue.clock = lambda: now
    job = submit(queue)
    lease, binding = stage(queue, job)
    for now in range(1, REVIEW, LEASE // 2):
        queue.action(job, "heartbeat", lease=lease)
    now = REVIEW
    with pytest.raises(Rejected):
        queue.action(job, "approve", binding=binding, reviewed=True, bed_ready=True)
    assert queue.action(job)["state"] == "failed"


def test_crash_after_grant_blocks_next_start(queue):
    now = 0
    queue.clock = lambda: now
    job = submit(queue)
    submit(queue, "another-request")
    lease, binding = stage(queue, job)
    queue.action(job, "approve", binding=binding, reviewed=True, bed_ready=True)
    with pytest.raises(Rejected):
        queue.action(job, "begin", lease=lease, binding="different")
    queue.action(job, "begin", lease=lease, binding=binding)
    for op in ("cancel", "approve", "begin", "completed"):
        with pytest.raises(Rejected):
            queue.action(job, op, lease=lease, binding=binding)
    now += LEASE
    assert not queue.claim() and queue.action(job)["state"] == "unknown"
    with pytest.raises(Rejected):
        queue.action(job, "reconcile")
    queue.action(job, "reconcile", printer_checked=True)
    assert queue.claim()["id"] != job


def auth(token):
    return {"Authorization": "Bearer " + token}


def test_client_auth_and_pairing(queue):
    with pytest.raises(ValueError):
        app(queue, REVIEWER, REVIEWER)
    for url in ("http://example.com", "http://127.0.0.1@example.com", "https://bad:secret@example.com"):
        with pytest.raises(ValueError):
            Client(url, AGENT)
    with TestClient(app(queue, REVIEWER, WORKER, AGENT)) as client:
        url = "/jobs?format=stl&profile=standard&printer=h2d&material=PLA"
        assert client.get("/jobs").status_code == 401
        assert client.get("/jobs", headers=auth(WORKER)).status_code == 403
        assert client.get("/").headers["cache-control"] == "no-store"
        assert client.get("/mobile.js").status_code == 200
        headers = {**auth(AGENT), "Idempotency-Key": KEY}
        assert client.post(url.replace("PLA", "ABS"), headers=headers, content=b"x").status_code == 400
        job = client.post(url, headers=headers, content=b"x").json()["id"]
        assert client.post("/worker/claim", headers=headers).status_code == 403
        assert client.post("/worker/claim", headers=auth(WORKER), json={"target": "other"}).status_code == 403
        for token in (WORKER, AGENT):
            assert client.post(f"/jobs/{job}/approve", headers=auth(token), json={}).status_code == 403
        assert client.post(f"/worker/{job}/approve", headers=auth(WORKER), json={}).status_code == 403
        assert client.post(f"/jobs/{job}/cancel", headers=auth(REVIEWER), json={}).json()["state"] == "canceled"


class LocalClient:
    """Exercise worker calls across the same HTTP routes. Simulate the separate reviewer."""
    def __init__(self, web):
        self.web = web
        self.canceled = False

    def request(self, path, body=None):
        result = self.web.post(path, headers=auth(WORKER), json=body)
        if result.status_code != 200:
            raise Rejected(result.text)
        job = result.json()
        if path.endswith("/review"):
            url = "/jobs/" + job["id"]
            if self.canceled:
                self.web.post(url + "/cancel", headers=auth(REVIEWER), json={})
            else:
                data = dict(binding=job["binding"], bed_ready=True, reviewed=True)
                assert self.web.post(url + "/approve", headers=auth(REVIEWER), json=data).status_code == 200
                assert self.web.post(url + "/approve", headers=auth(REVIEWER), json=data).status_code == 409
        return job


class FakePrinter:
    def __init__(self, second=READY, lost=False):
        self.starts = 0
        self.states = iter(["printing", "completed"])
        self.probes = iter([READY, second])
        self.lost = lost

    def probe(self):
        return next(self.probes)

    def submit(self, package, device):
        assert package == PACKAGE and device == READY
        self.starts += 1
        if self.lost:
            raise TimeoutError("private details")
        return "receipt"

    def status(self, receipt):
        assert receipt == "receipt"
        return next(self.states)


def fake_slice(stl, profile, key):
    assert key == "h2d"
    assert geometry(stl, "stl", False)[1] == [10, 10, 20] and profile == "fit"
    return PACKAGE, SUMMARY.copy()


@pytest.mark.parametrize("case", ["manual", "direct", "offline", "busy", "material", "firmware", "wrong",
                                  "lost", "cancel", "invalid", "slice", "hash", "connect", "blank_id",
                                  "storage", "connect_missing", "printer_failed", "printer_canceled"])
def test_worker(queue, tmp_path, case, monkeypatch):
    device = {"busy": {"idle": False}, "offline": {"authorized": False}, "material": {"material": "ABS"},
              "firmware": {"firmware": ""}, "wrong": {"target": "other"}}
    printer = FakePrinter(replace(READY, **device.get(case, {})), lost=case == "lost")
    if case.startswith("printer_"):
        printer.states = iter(["printing", case.removeprefix("printer_")])
    opened = []

    def launch(path):
        if case == "connect_missing":
            raise OSError("private details")
        opened.append(path)

    monkeypatch.setattr("slicerbridge.mobile.worker.import_connect", launch)
    job = queue.submit(KEY, b"bad" if case == "invalid" else model(), "3mf", "fit", "h2d", "PLA")["id"]

    def slicer(*args):
        if case == "slice":
            raise RuntimeError("private details")
        package, summary = fake_slice(*args)
        if case == "blank_id":
            summary["model_id"] = ""
        return (b"other" if case == "hash" else package), summary

    with TestClient(app(queue, REVIEWER, WORKER)) as web:
        client = LocalClient(web)
        client.canceled = case == "cancel"

        def run():
            output = queue.database if case == "storage" else tmp_path
            return cycle(client, output, TARGET, printer=None if case in ("manual", "storage", "connect", "connect_missing") else printer,
                         connect=case.startswith("connect"), poll=0, slice_fn=slicer)

        if client.canceled:
            with pytest.raises(Rejected):
                run()
        else:
            assert run()
        assert not run()
    result = queue.action(job)
    assert printer.starts == int(case in ("direct", "lost", "printer_failed", "printer_canceled"))
    assert "private details" not in json.dumps(result)
    assert bool(opened) == (case == "connect")
    if case in ("manual", "connect", "blank_id", "connect_missing"):
        assert result["state"] == "handoff"
        if case == "connect_missing":
            assert result["events"][-1]["reason"] == "connect_unavailable"
        assert (tmp_path / (job + ".gcode.3mf")).read_bytes() == PACKAGE
    else:
        assert result["state"] == {"direct": "completed", "lost": "unknown", "cancel": "canceled",
                                   "printer_canceled": "canceled"}.get(case, "failed")
        assert not list(tmp_path.glob("*.3mf"))


def test_agent_mcp_cannot_start_a_job(queue):
    class Agent:
        def upload(self, model, kind, profile, key, printer):
            return queue.submit(key, model, kind, profile, printer, "PLA")

    mcp = mobile_mcp(Agent())
    tools = asyncio.run(mcp.list_tools())
    assert {t.name for t in tools} == {"queue_model", "print_status"}
    args = dict(model_base64=base64.b64encode(model()).decode(), file_format="3mf", profile="fit", idempotency_key=KEY)
    asyncio.run(mcp.call_tool("queue_model", args))
    assert queue.recent()[0]["state"] == "queued"


@pytest.mark.slicer
@pytest.mark.skipif(os.getenv("SLICERBRIDGE_SLICER_TESTS") != "1" or not printers.SLICERS["bambu"].installed,
                    reason="Needs installed Bambu Studio and SLICERBRIDGE_SLICER_TESTS=1")
@pytest.mark.parametrize("profile", ["standard", "fit"])
@pytest.mark.parametrize("printer", ["h2d", "h3c"])
def test_real_mobile_package(profile, printer):
    data, review = prepare(geometry(model(), "3mf", profile == "fit")[0], profile, printer)
    assert review["package_sha256"] == sha(data)
    assert review["grams"] > 0 and review["layers"] > 1


def test_h3c_pairing_and_review(tmp_path):
    q = Queue(tmp_path / "jobs", printer="h3c")
    with pytest.raises(Rejected):
        submit(q)
    client = TestClient(app(q, REVIEWER, WORKER))
    auth = {"Authorization": "Bearer " + REVIEWER}
    assert client.get("/target", headers=auth).json() == {"printer": "h3c", "target": "bench-h3c"}
    job = q.submit(KEY, b"model", "stl", "fit", "h3c", "PLA")["id"]
    assert client.post("/worker/claim", json={"target": q.target, "printer": "h2d"},
                       headers={"Authorization": "Bearer " + WORKER}).status_code == 403
    lease = q.claim()["lease"]
    for op in ("validating", "slicing"):
        q.action(job, op, lease=lease)
    review = dict(SUMMARY, mode="manual", target=q.target)
    with pytest.raises(Rejected):
        q.action(job, "review", lease=lease, review=review)
    review["model_id"] = "N10"
    assert q.action(job, "review", lease=lease, review=review)["state"] == "awaiting_approval"
