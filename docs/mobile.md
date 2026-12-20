# Mobile queue for one H2D or H3C

**Experimental. The built-in worker stops at file handoff.** A phone or the separate mobile MCP
server can enqueue a model while the workstation is offline. Bambu Studio on the paired workstation
slices it. The reviewer checks the preview on the phone and releases that exact file. A person
finishes in the vendor application. No firmware or unattended start has been verified on hardware.

## Run a private instance

Use this branch on both hosts. On macOS or Windows, install Bambu Studio on the worker and run
`python -m pip install -e ".[mobile]"` in a virtual environment. Configure three different random
secrets using your environment or secret manager. Generate each with `secrets.token_urlsafe(32)`
in Python. Never use a printer access code, place credentials in a URL or commit a secret file.

| Secret | Provision to | Rights |
| --- | --- | --- |
| `SB_REVIEW_TOKEN` | Server and phone | Upload, inspect, approve, cancel, reconcile |
| `SB_WORKER_TOKEN` | Server and one worker | Claim, renew lease and report work |
| `SB_AGENT_TOKEN` | Server and optional agent | Upload and inspect only. Omit on server to disable |

Pair out of band by sharing the worker secret and a non-sensitive target alias between server and
worker. Use a dedicated private directory per instance. Keep the alias stable. To unpair, stop the
worker, reconcile any outstanding submission, change the server's worker token and restart it.
Tokens are bearer credentials. Anyone with a token can exercise its entire role on this single-owner
queue. Use trusted clients and trusted model sources.

For H3C, pass `--printer h3c --target bench-h3c` in place of `--target bench-h2d` on both commands.
The phone reads the paired model automatically. MCP uploads must specify `printer="h3c"`.
H2D remains the default. Keep separate databases for each printer.

Run on the server with a persistent, user-private database path outside the checkout.

```sh
python -m slicerbridge.mobile serve --database /private/path/jobs.sqlite3 --target bench-h2d
```

The service listens only on 127.0.0.1 port 8815. For a phone, give it a dedicated private HTTPS
origin through a trusted reverse proxy or VPN with TLS. Forward the Authorization header and root
paths, enforce a 12 MiB upload limit and disable request-body logging and caching. Do not forward
printer ports. No internet-facing deployment, proxy, sign-up or printer discovery is included.
For a one-computer test only, use `http://127.0.0.1:8815`. Keep the server and workstation clocks
correct. Use restrictive directory ACLs on Windows. See [data retention](privacy.md).

On the workstation set `SB_ORIGIN` to that origin and supply only the worker secret. Use an
absolute path to a user-private output folder. On Windows use a Windows directory in both commands.

```sh
python -m slicerbridge.mobile worker --target bench-h2d --output /private/path/plates
```

The worker polls outbound, processes one job at a time and renews its lease while slicing.
`--once` checks for one job and waits through review if one is claimed. Keep one worker running
and avoid concurrent slicer CLI runs on that workstation.

## Submit and review

1. Open the private origin in the mobile browser and enter the reviewer token. It stays in page
   memory. Sign out to reload. A recent job can be reopened after a reload.
2. Upload a binary or ASCII STL, or a millimetre core 3MF with one mesh object and one build item.
   The worker applies its build transform and rewrites only triangle coordinates to a clean STL.
   No multi-part assemblies, vendor project overrides, presliced jobs or multi-material mapping.
   Limits are 12 MiB uploaded, 24 MiB core XML and 240,000 triangles. Studio remains responsible
   for final plate fit. There is no scale-to-fit retry.
3. Choose the process. Both use the paired printer’s 0.4 mm profile, Generic PLA and textured PEI.
   **Standard** keeps orientation and uses 0.16 mm Standard. **Fit** rotates +90° around X and
   uses 0.20 mm Standard, four walls, 30% infill, 5 mm outside brim and automatic normal supports.
   Use Fit only for models designed to print on that edge.
4. Check the alias, dimensions, plate thumbnail, estimates and settings. The thumbnail comes from
   the new slice. It cannot show whether the actual bed is clear. Review the toolpaths and
   supports in Studio before printing. The details show SHA-256 of the source and exact package.
5. **Approve file handoff** writes `<job-id>.gcode.3mf` on the workstation. Verify the file hash,
   exact connected printer, supported firmware, idle state, 0.4 mm nozzle and PLA mapping in the
   authenticated vendor app. Confirm the correct plate is installed and clear. Stop if the app
   cannot validate compatibility. Never edit the package to force acceptance.

The optional `--connect` flag requests [Bambu Connect's interactive file import](https://blog.bambulab.com/firmware-update-introducing-new-authorization-control-system-2/)
on macOS or Windows. Only enable it with the official app installed and its URL handler registered.
The worker attempts the import only with a matching model ID (H2D O1D or H3C N10). Some Studio versions leave the
ID blank, which forces manual handoff. The launcher has only been exercised with a test double.
A successful URL launch proves neither printer selection nor printing. A launch error leaves the
verified file in the output folder. Check the app before opening a second copy.

## Agent and HTTP contract

Start `python -m slicerbridge.mobile mcp` over stdio with only `SB_ORIGIN` and `SB_AGENT_TOKEN`.
It provides `queue_model(model_base64, file_format, profile, idempotency_key)` and
`print_status(job_id)`. Supply file bytes as base64, never a URL or a worker path. Prefer raw HTTP
for large uploads. The normal `slicerbridge mcp` command has no mobile tools.

Use `Authorization: Bearer <role-token>` on all API requests. Only static UI assets are anonymous.

| Method and path | Body or response |
| --- | --- |
| `POST /jobs?format=stl&printer=h2d&material=PLA&profile=fit` | Raw bytes. Format can be `3mf`, profile can be `standard`. Supply `Idempotency-Key` with 12–128 letters, digits, underscores or hyphens. Reuse it for retries. |
| `GET /jobs` or `GET /jobs/{id}` | Recent summaries or one job including state, audit events and review when ready. |
| `POST /jobs/{id}/approve` | Reviewer JSON with the current `binding` and `reviewed: true`. A direct adapter would also require `bed_ready: true`. |
| `POST /jobs/{id}/cancel` | Reviewer JSON `{}` before submission. After that use the printer controls. |
| `POST /jobs/{id}/reconcile` | Reviewer JSON `{"printer_checked":true}` only after physically checking an unknown job. Releases the queue without asserting print success. |

A reused key with a changed source or target, late approval or stale lease returns 409. A new key
is a new request. The API caps pending inputs at 20. The worker token authenticates the private
`/worker/claim` and `/worker/{id}/{action}` calls. Claims require the configured alias. Do not give
the agent either privileged token.

## Recovery and hardware acceptance

SQLite serializes each claim and state transition. Review expires in 15 minutes. An approval binds
the job, lease, model digest, target, profile and full review including the preview and package digest.
It expires after 60 seconds. A lease lost before dispatch discards the review and queues a new slice.
A late or canceled worker cannot claim a dispatch grant. The server commits `submitting` before
releasing a single grant. A lost response or expired lease during submission or printing leads to
`unknown`. Check the machine and reconcile manually. Never resubmit on a timeout.

The shipped command has no direct driver. The `Printer` protocol in `worker.py` defines the local
boundary for a future authorized integration. Tests inject a fake and check live preflight before
and after approval, a single submission, job-specific status and lost acknowledgements. Before
enabling a real driver, verify the supported authorization method and firmware on the intended printer,
bind the alias to that physical device, test busy and offline refusals, and witness one approved
start and matching completion. Leave direct mode unavailable until those checks are possible.

To stop the experiment, stop the worker and server and remove the private proxy route. Keep the
database for outstanding job reconciliation and idempotency. No default CLI, plugin, printer
configuration or background service needs reverting.

## Verification

Run `pytest -q` and `ruff check .` with the dev and mobile extras. Run
`SLICERBRIDGE_SLICER_TESTS=1 pytest -m slicer` with installed slicers to build both profiles using
synthetic geometry. For a private bench check, queue the source before launching the worker,
review the output through the browser, and compare the final file SHA-256 with the review.
Repeat the slice and compare `commands_sha256` separately. ZIP metadata and slicer comments can
change. The package digest always covers every byte. Keep all real models and screenshots private.
