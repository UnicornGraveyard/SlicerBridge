"""Single-worker SQLite queue. Every decision, state change and audit entry commits together."""
from __future__ import annotations

import base64
import json
import re
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path

from .model import MAX_MODEL
from .slice import MODEL_IDS, PROFILES, sha

LEASE = 60
REVIEW = 15 * 60
APPROVAL = 60
DISPATCH = {"submitting", "printing"}
TERMINAL = {"handoff", "failed", "completed", "unknown", "canceled", "reconciled"}
ERRORS = {"invalid_model", "slice_failed", "artifact_changed", "printer_unavailable"}


class Rejected(Exception):
    def __init__(self, message="Job or lease changed. Refresh before continuing.", status=409):
        super().__init__(message)
        self.status = status


def check(ok, message="Invalid request", status=400):
    if not ok:
        raise Rejected(message, status)


def fingerprint(value):
    return sha(json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":")).encode())


def record(job, state, now, reason=None):
    job["state"] = state
    job["events"].append(dict(at=now, state=state, reason=reason))


def public(job):
    return {k: v for k, v in job.items() if k not in ("lease", "until")}


class Queue:
    def __init__(self, database: Path, clock=time.time, *, target=None, printer="h2d"):
        check(printer in MODEL_IDS, "Unknown printer")
        self.printer = printer
        if target is None:
            target = "bench-" + printer
        check(re.fullmatch("[A-Za-z0-9_-]{1,40}", target), "Invalid target alias")
        self.target = target
        self.database, self.clock = database, clock
        database.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        database.touch(mode=0o600, exist_ok=True)
        with closing(sqlite3.connect(database)) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                       id TEXT PRIMARY KEY, key TEXT UNIQUE, request TEXT, model BLOB,
                       state TEXT, body TEXT)""")

    @staticmethod
    def _save(db, job):
        # Keep the idempotency record after dropping terminal jobs' source blobs.
        db.execute("""UPDATE jobs SET state=?, body=?, model=CASE WHEN ? THEN NULL ELSE model END
                      WHERE id=?""", (job["state"], json.dumps(job), job["state"] in TERMINAL, job["id"]))

    @contextmanager
    def transaction(self):
        with closing(sqlite3.connect(self.database, timeout=10)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            now = int(self.clock())
            for (raw,) in db.execute("SELECT body FROM jobs WHERE state IN "
                                     "('claimed','validating','slicing','awaiting_approval','approved','submitting','printing')"):
                job = json.loads(raw)
                state = job["state"]
                if state in ("awaiting_approval", "approved") and job["deadline"] <= now:
                    record(job, "failed", now, "approval_expired")
                elif job["until"] > now:
                    continue
                elif state in DISPATCH:
                    record(job, "unknown", now, "status_lost")
                else:
                    for field in ("lease", "until", "review", "binding", "deadline"):
                        job.pop(field, None)
                    record(job, "queued", now, "lease_expired")
                self._save(db, job)
            # Persist expiry even when the caller presents a stale lease.
            try:
                yield db, now
            except Rejected:
                db.commit()
                raise

    def submit(self, key, model, kind, profile, printer, material):
        check(isinstance(key, str) and re.fullmatch(r"[\w-]{12,128}", key))
        check(0 < len(model) <= MAX_MODEL and kind in ("stl", "3mf"))
        check(profile in PROFILES and printer == self.printer and material == "PLA", "Unsupported print target")
        spec = dict(source_sha256=sha(model), kind=kind, printer=printer, target=self.target,
                    material=material, profile=profile)
        with self.transaction() as (db, now):
            row = db.execute("SELECT request,body FROM jobs WHERE key=?", (key,)).fetchone()
            if row:
                check(row[0] == fingerprint(spec), "Key already used for another request", 409)
                return public(json.loads(row[1]))
            check(db.execute("SELECT count(*) FROM jobs WHERE model IS NOT NULL").fetchone()[0] < 20,
                  "Queue full. Finish or cancel a pending job.", 429)
            job = dict(id=secrets.token_hex(16), spec=spec, events=[])
            record(job, "queued", now)
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?)",
                       (job["id"], key, fingerprint(spec), model, "queued", json.dumps(job)))
            return public(job)

    def recent(self):
        with self.transaction() as (db, _):
            rows = db.execute("""SELECT body FROM jobs ORDER BY
                               state IN ('unknown','awaiting_approval','submitting','printing') DESC, rowid DESC LIMIT 20""")
            return [dict(id=j["id"], state=j["state"], spec=j["spec"]) for j in (json.loads(r[0]) for r in rows)]

    def claim(self):
        with self.transaction() as (db, now):
            # Only one outstanding lease. An ambiguous start also blocks the next
            # dispatch until the operator has reconciled the physical machine.
            if db.execute("SELECT 1 FROM jobs WHERE state NOT IN "
                          "('queued','canceled','failed','completed','handoff','reconciled') LIMIT 1").fetchone():
                return {}
            row = db.execute("SELECT body,model FROM jobs WHERE state='queued' ORDER BY rowid LIMIT 1").fetchone()
            if not row:
                return {}
            job = json.loads(row[0])
            check(job["spec"]["printer"] == self.printer and job["spec"]["target"] == self.target, "Queue target changed. Cancel the old job.", 409)
            job.update(lease=secrets.token_hex(32), until=now + LEASE)
            record(job, "claimed", now)
            self._save(db, job)
            return dict(id=job["id"], spec=job["spec"], lease=job["lease"], model=base64.b64encode(row[1]).decode())

    def action(self, identifier, op="get", **params):
        with self.transaction() as (db, now):
            row = db.execute("SELECT body FROM jobs WHERE id=?", (identifier,)).fetchone()
            check(row, "Job not found", 404)
            job = json.loads(row[0])
            state = job["state"]
            if op == "get":
                return public(job)
            if op == "cancel" and state not in DISPATCH | TERMINAL:
                record(job, "canceled", now)
            elif op == "approve" and state == "awaiting_approval":
                check(params.get("binding") == job["binding"] and params.get("reviewed") is True,
                      "Review this exact slice first", 409)
                if job["review"]["mode"] == "direct":
                    check(params.get("bed_ready") is True, "Confirm bed readiness")
                job["deadline"] = now + APPROVAL
                record(job, "approved", now)
            elif op == "reconcile" and state == "unknown":
                check(params.get("printer_checked") is True, "Check the printer before releasing the queue")
                record(job, "reconciled", now, "operator_reconciled")
            elif op in ("approve", "cancel", "reconcile"):
                raise Rejected()
            else:
                if state in TERMINAL or not job.get("lease") or job["lease"] != params.get("lease"):
                    raise Rejected()
                self._worker(job, op, now, params)
                job["until"] = now + LEASE
            self._save(db, job)
            return public(job)

    @staticmethod
    def _worker(job, op, now, params):
        state = job["state"]
        reason = params.get("reason")
        if op == "heartbeat":
            return
        if op == "review" and state == "slicing":
            review = params.get("review")
            check(isinstance(review, dict) and review.get("mode") in ("manual", "connect", "direct"))
            check(review.get("target") == job["spec"]["target"], "Paired target changed", 409)
            check(review.get("mode") != "direct" or review.get("firmware"), "Unverified firmware")
            check(isinstance(review.get("package_sha256"), str) and re.fullmatch("[0-9a-f]{64}", review["package_sha256"]))
            check(isinstance(review.get("preview"), str) and review["preview"].startswith("iVBORw0KGgo"))
            model = MODEL_IDS[job["spec"]["printer"]]
            check(review.get("model_id") == model or (review["mode"] == "manual" and not review.get("model_id")))
            job.update(review=review, deadline=now + REVIEW,
                       binding=fingerprint([job["id"], job["lease"], job["spec"], review]))
            record(job, "awaiting_approval", now)
        elif op == "begin" and state == "approved":
            check(params.get("binding") == job["binding"], "Approval changed", 409)
            record(job, "submitting", now)
        elif op == "handoff" and state == "submitting" and job["review"]["mode"] != "direct":
            check(reason in (None, "connect_unavailable"))
            record(job, "handoff", now, reason)
        elif op == "storage_failed" and state == "submitting" and job["review"]["mode"] != "direct":
            record(job, "failed", now, "storage_failed")
        elif op == "printing" and state == "submitting" and job["review"]["mode"] == "direct":
            record(job, "printing", now)
        elif op == "completed" and state == "printing":
            record(job, "completed", now)
        elif op in ("printer_failed", "printer_canceled") and state == "printing":
            record(job, op.removeprefix("printer_"), now, op)
        elif op in ("validating", "slicing") and state == {"validating": "claimed", "slicing": "validating"}[op]:
            record(job, op, now)
        elif op == "failed" and state not in DISPATCH and reason in ERRORS:
            record(job, op, now, reason)
        elif op == "unknown" and state in DISPATCH:
            record(job, op, now, "submission_uncertain")
        else:
            raise Rejected()
