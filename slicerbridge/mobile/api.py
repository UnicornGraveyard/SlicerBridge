"""Private single-owner origin. Only the reviewer can release a job."""
from __future__ import annotations

import json
import secrets
from pathlib import Path

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from .model import MAX_MODEL
from .queue import Queue, Rejected, check

STATIC = Path(__file__).parent
HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'self'; img-src data:; style-src 'self' 'unsafe-inline'; "
                               "frame-ancestors 'none'; base-uri 'none'; form-action 'none'; object-src 'none'",
}


async def read(request, limit):
    body = bytearray()
    async for part in request.stream():
        check(len(body) + len(part) <= limit, "Upload too large", 413)
        body.extend(part)
    return bytes(body)


def app(queue: Queue, reviewer: str, worker: str, agent: str | None = None):
    roles = {"reviewer": reviewer, "worker": worker}
    if agent:
        roles["agent"] = agent
    if len(set(roles.values())) != len(roles) or any(
        not t or not t.isascii() or not t.isprintable() or len(t.strip()) < 32 for t in roles.values()
    ):
        raise ValueError("Use distinct random bearer tokens of at least 32 ASCII characters")

    async def page(request):
        script = request.url.path == "/mobile.js"
        name = "mobile.js" if script else "index.html"
        return Response((STATIC / name).read_bytes(), media_type="text/javascript" if script else "text/html",
                        headers=HEADERS)

    async def dispatch(request):
        auth = request.headers.get("authorization", "").encode()
        role = next((k for k, token in roles.items() if secrets.compare_digest(auth, f"Bearer {token}".encode())), None)
        check(role, "Check the access token", 401)
        path = request.path_params
        job, op = path.get("job"), path.get("op")
        if request.url.path.startswith("/worker/"):
            check(role == "worker", "Worker only", 403)
            if not job:
                claim = json.loads(await read(request, 256))
                check(isinstance(claim, dict) and claim.get("target") == queue.target and
                      claim.get("printer", "h2d") == queue.printer, "Wrong paired worker", 403)
                return await run_in_threadpool(queue.claim)
            check(op not in ("get", "approve", "cancel", "reconcile"), "Reviewer only", 403)
        else:
            check(role != "worker", "Client only", 403)
            if request.url.path == "/target":
                return dict(printer=queue.printer, target=queue.target)
            if request.method == "GET":
                if job:
                    return await run_in_threadpool(queue.action, job)
                return await run_in_threadpool(queue.recent)
            if not job:
                args = request.query_params
                return await run_in_threadpool(queue.submit, request.headers.get("idempotency-key"),
                                               await read(request, MAX_MODEL), args.get("format"),
                                               args.get("profile"), args.get("printer"), args.get("material"))
            check(role == "reviewer" and op in ("cancel", "approve", "reconcile"), "Reviewer only", 403)
        try:
            params = json.loads(await read(request, 768 * 1024 if op == "review" else 1024))
        except (ValueError, RecursionError):
            raise Rejected("Malformed JSON", 400) from None
        check(isinstance(params, dict) and params.keys() <= {
            "binding", "bed_ready", "reviewed", "printer_checked", "lease", "review", "reason",
        })
        return await run_in_threadpool(queue.action, job, op, **params)

    async def api(request):
        try:
            return JSONResponse(await dispatch(request), headers=HEADERS)
        except Rejected as error:
            return JSONResponse({"error": str(error)}, status_code=error.status, headers=HEADERS)
        except (TypeError, ValueError, RecursionError):
            return JSONResponse({"error": "Invalid parameters"}, status_code=400, headers=HEADERS)

    return Starlette(routes=[
        Route("/", page), Route("/mobile.js", page),
        Route("/target", api), Route("/jobs", api, methods=["GET", "POST"]), Route("/jobs/{job}", api),
        Route("/jobs/{job}/{op}", api, methods=["POST"]),
        Route("/worker/claim", api, methods=["POST"]),
        Route("/worker/{job}/{op}", api, methods=["POST"]),
    ])
