# What the Claude plugin's .mcp.json starts. uv runs this file in the environment plugin/uv.lock
# describes, so the server is the slicerbridge package pinned there. Nothing else belongs here:
# Anthropic's directory reads this file to see what the plugin runs.
from slicerbridge.mcp_server import main

main()
