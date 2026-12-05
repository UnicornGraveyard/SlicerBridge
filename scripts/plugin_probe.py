#!/usr/bin/env python3
"""
plugin_probe.py -- start the Claude plugin's MCP server the way Claude does, and ask it who it is.

    python scripts/plugin_probe.py

Runs the command in plugin/.mcp.json with the plugin folder for ${CLAUDE_PLUGIN_ROOT} and every
slicer location left empty, speaks MCP to it over stdio, and exits 0 when the server answers as
"slicerbridge" and lists its tools. CI runs it on Linux, macOS and Windows, so a launch command
that the tests only read is also one that starts. Needs uv, a Python 3.12 or newer, and PyPI the
first time. Standard library only.
"""
from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
from pathlib import Path

PLUGIN = Path(__file__).resolve().parent.parent / "plugin"
WAIT = 300  # seconds for one answer: the first start downloads the locked packages


def command() -> tuple[list[str], dict[str, str]]:
    """The launch command and environment from .mcp.json, as Claude fills them in."""
    server = json.loads((PLUGIN / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]["slicerbridge"]
    argv = [a.replace("${CLAUDE_PLUGIN_ROOT}", str(PLUGIN)) for a in [server["command"], *server["args"]]]
    return argv, {**os.environ, **{name: "" for name in server.get("env", {})}}  # an unset location is ""


def probe() -> list[str]:
    """Problems with the launch; empty when the server started and answered."""
    argv, env = command()
    proc = subprocess.Popen(argv, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8")
    answers: queue.Queue[str] = queue.Queue()
    threading.Thread(target=lambda: [answers.put(line) for line in proc.stdout], daemon=True).start()

    def ask(message: dict) -> dict:
        proc.stdin.write(json.dumps(message) + "\n")
        proc.stdin.flush()
        return json.loads(answers.get(timeout=WAIT)).get("result", {}) if "id" in message else {}

    try:
        hello = ask({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "plugin_probe", "version": "0"}}})
        ask({"jsonrpc": "2.0", "method": "notifications/initialized"})
        tools = [t["name"] for t in ask({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}).get("tools", [])]
    except (queue.Empty, OSError, ValueError) as e:
        proc.kill()
        return [f"no answer from `{' '.join(argv)}` ({type(e).__name__}); it exited {proc.wait()}"]
    proc.stdin.close()
    try:
        proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        proc.kill()
    problems = []
    if hello.get("serverInfo", {}).get("name") != "slicerbridge":
        problems.append(f"the server calls itself {hello.get('serverInfo')}, not slicerbridge")
    if "convert_model" not in tools:
        problems.append(f"convert_model isn't among its tools: {tools}")
    if not problems:
        print(f"the plugin's server started and lists {len(tools)} tools: {', '.join(tools)}")
    return problems


if __name__ == "__main__":
    found = probe()
    for p in found:
        print(f"!! {p}")
    sys.exit(1 if found else 0)
