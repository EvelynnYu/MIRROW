"""CLI entrypoint for windows-power-mcp."""

from __future__ import annotations

import sys

from .server import create_server


def main() -> None:
    if "--ui" in sys.argv[1:]:
        from .web_ui import main as ui_main

        rest = [arg for arg in sys.argv[1:] if arg != "--ui"]
        ui_main(rest)
        return
    create_server().run(transport="stdio")


if __name__ == "__main__":
    main()
