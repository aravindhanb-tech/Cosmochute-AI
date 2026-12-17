"""python -m backend.aios.mcp <server> [--http PORT]   (STDIO by default; HTTP binds 127.0.0.1 only)"""
from __future__ import annotations

import sys

from backend.aios.mcp import SERVERS, build


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in SERVERS:
        print("usage: python -m backend.aios.mcp {" + "|".join(SERVERS) + "} [--http PORT]", file=sys.stderr)
        return 2
    mcp = build(argv[0])
    if "--http" in argv:
        port = int(argv[argv.index("--http") + 1])
        mcp.run(transport="http", host="127.0.0.1", port=port, show_banner=False)
    else:
        mcp.run(transport="stdio", show_banner=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
