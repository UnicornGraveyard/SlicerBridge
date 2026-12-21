"""Explicit entry points. Nothing runs in the background on installation."""
import argparse
import http.client
import os
from pathlib import Path
import sys
import time

from .client import Client, mobile_mcp
from .queue import Queue, Rejected
from .slice import MODEL_IDS


def main():
    parser = argparse.ArgumentParser(prog="python -m slicerbridge.mobile")
    commands = parser.add_subparsers(dest="command", required=True)
    server = commands.add_parser("serve")
    server.add_argument("--database", type=Path, required=True)
    server.add_argument("--port", type=int, default=8815)
    worker = commands.add_parser("worker")
    worker.add_argument("--output", type=Path, required=True)
    for command in (server, worker):
        command.add_argument("--printer", choices=MODEL_IDS, default="h2d")
        command.add_argument("--target", help="Local printer alias, defaults to bench-<printer>")
    worker.add_argument("--connect", action="store_true", help="Offer interactive Bambu Connect import when compatible")
    worker.add_argument("--once", action="store_true")
    commands.add_parser("mcp")
    args = parser.parse_args()
    if os.name == "posix":
        os.umask(0o077)
    if args.command == "serve":
        import uvicorn
        from .api import app

        service = app(Queue(args.database, target=args.target, printer=args.printer), os.environ["SB_REVIEW_TOKEN"], os.environ["SB_WORKER_TOKEN"],
                      os.getenv("SB_AGENT_TOKEN"))
        uvicorn.run(service, host="127.0.0.1", port=args.port, access_log=False, proxy_headers=False)
        return
    origin = os.environ["SB_ORIGIN"]
    if args.command == "mcp":
        mobile_mcp(Client(origin, os.environ["SB_AGENT_TOKEN"])).run()
        return
    from .worker import cycle

    client = Client(origin, os.environ.pop("SB_WORKER_TOKEN"))
    # Keep queue secrets out of Bambu Studio and URL handler child processes.
    for secret in ("SB_REVIEW_TOKEN", "SB_AGENT_TOKEN"):
        os.environ.pop(secret, None)
    while True:
        try:
            worked = cycle(client, args.output, args.target or "bench-" + args.printer,
                           connect=args.connect, key=args.printer)
        except (OSError, http.client.HTTPException, Rejected, ValueError) as error:
            print(f"Worker interrupted ({type(error).__name__}). Check pairing and queue status.", file=sys.stderr)
            if args.once:
                return 1
            worked = False
        if args.once:
            return 0
        if not worked:
            time.sleep(5)


if __name__ == "__main__":
    sys.exit(main())
