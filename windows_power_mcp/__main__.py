"""CLI entrypoint for windows-power-mcp."""

from __future__ import annotations

import os

from .server import create_server


def main() -> None:
    transport = str(os.getenv("WINDOWS_POWER_MCP_TRANSPORT", "stdio") or "stdio").strip()
    server = create_server()
    server.run(transport=transport)


if __name__ == "__main__":
    main()
