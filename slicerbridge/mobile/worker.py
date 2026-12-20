"""One outbound worker. Never replay a dispatch, including after a lost response."""
from __future__ import annotations

import base64
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from urllib.parse import urlencode, quote

from .client import Client
from .model import geometry, require
from .queue import APPROVAL, LEASE, fingerprint
from .slice import BED, MODEL_IDS, prepare, sha


@dataclass(frozen=True)
class Device:
    # Only a local adapter may attest these. A profile is never proof of readiness.
    target: str
    firmware: str
    authorized: bool
    idle: bool
    model: str
    material: str
    nozzle: float
    plate: str


class Printer(Protocol):
    """Boundary for a vendor-authorized direct sender. None ships enabled."""
    def probe(self) -> Device: ...
    def submit(self, package: bytes, device: Device) -> str: ...
    def status(self, receipt: str) -> str: ...


def import_connect(path: Path):
    """Open the vendor's confirmation UI. URL acceptance is not printer acceptance."""
    query = urlencode(dict(path=str(path.resolve()), name=path.stem, version="1.0.0"), quote_via=quote)
    url = "bambu-connect://import-file?" + query
    if sys.platform == "darwin":
        subprocess.run(["/usr/bin/open", "-a", "Bambu Connect", url], check=True,
                       timeout=10, capture_output=True)
    elif sys.platform == "win32":
        os.startfile(url)
    else:
        raise OSError("Bambu Connect requires macOS or Windows")


def cycle(client: Client, output: Path, target: str, *, connect=False, printer: Printer | None = None,
          poll=3, slice_fn=prepare, key="h2d") -> bool:
    """Claim at most one job. Losing the lease always unwinds this call."""
    claim = client.request("/worker/claim", {"target": target, "printer": key})
    if not claim:
        return False
    identifier, lease, spec = claim["id"], claim["lease"], claim["spec"]
    require(re.fullmatch("[0-9a-f]{32}", identifier) and re.fullmatch("[A-Za-z0-9_-]{1,40}", target))
    require(key in MODEL_IDS and spec["printer"] == key and spec["material"] == "PLA" and spec["target"] == target)

    def post(op, **fields):
        return client.request(f"/worker/{identifier}/{op}", dict(lease=lease, **fields))

    post("validating")
    try:
        model = base64.b64decode(claim["model"], validate=True)
        require(sha(model) == spec["source_sha256"])
        stl, size = geometry(model, spec["kind"], spec["profile"] == "fit", key)
    except Exception:
        post("failed", reason="invalid_model")
        return True
    post("slicing")
    with ThreadPoolExecutor(max_workers=1) as pool:
        task = pool.submit(slice_fn, stl, spec["profile"], key)
        while not wait([task], timeout=LEASE // 3).done:
            post("heartbeat")
        try:
            package, review = task.result()
            require(sha(package) == review["package_sha256"])
        except Exception:
            post("failed", reason="slice_failed")
            return True

    mode = "manual"
    device = None
    if review["model_id"] == MODEL_IDS[key]:
        if printer is not None:
            try:
                device = printer.probe()
                require(device.firmware and device == Device(target, device.firmware, True, True, key.upper(), "PLA", 0.4, BED))
            except Exception:
                post("failed", reason="printer_unavailable")
                return True
            mode = "direct"
        elif connect:
            mode = "connect"
    review.update(size=size, mode=mode, target=target, firmware=device.firmware if device else "")
    binding = fingerprint([identifier, lease, spec, review])
    job = post("review", review=review)
    while job["state"] == "awaiting_approval":
        time.sleep(poll)
        job = post("heartbeat")
    require(job["state"] == "approved" and job["binding"] == binding)
    if device:
        try:
            require(printer.probe() == device)
        except Exception:
            post("failed", reason="printer_unavailable")
            return True
    if sha(package) != review["package_sha256"]:
        post("failed", reason="artifact_changed")
        return True
    # Commit the irreversible boundary before talking to any external program.
    # A lost response leaves the job submitting -> unknown, never retryable.
    start = time.monotonic()
    grant = post("begin", binding=binding)
    require(grant["state"] == "submitting" and grant["binding"] == binding)
    require(time.monotonic() - start < min(LEASE, APPROVAL) / 2)
    if not device:
        dest = output / f"{identifier}.gcode.3mf"
        try:
            output.mkdir(mode=0o700, parents=True, exist_ok=True)
            # Publish a complete file or none. Do not leave a partial .3mf on a full disk.
            pending = dest.with_suffix(".partial")
            with pending.open("xb") as f:
                f.write(package)
                f.flush()
                os.fsync(f.fileno())
            require(not dest.exists() and sha(pending.read_bytes()) == review["package_sha256"])
            pending.rename(dest)
        except (OSError, ValueError):
            post("storage_failed")
            return True
        if mode == "connect":
            try:
                import_connect(dest)
            except (OSError, subprocess.SubprocessError):
                post("handoff", reason="connect_unavailable")
                return True
        post("handoff")
        return True
    try:
        receipt = printer.submit(package, device)
        require(receipt)
        # Require a matching live job. A submission receipt alone proves nothing.
        state = printer.status(receipt)
        require(state == "printing")
        post("printing")
        while state == "printing":
            time.sleep(poll)
            post("heartbeat")
            state = printer.status(receipt)
        require(state in ("completed", "failed", "canceled"))
        post("completed" if state == "completed" else "printer_" + state)
    except Exception:
        # Never send device data, paths, subprocess logs or raw errors upstream.
        post("unknown")
    return True
