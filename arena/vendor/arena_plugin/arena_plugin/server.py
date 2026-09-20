"""Uvicorn entry point: ``python -m arena_plugin.server``."""

from __future__ import annotations

import argparse
import os


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="arena-plugin-server")
    parser.add_argument(
        "--host",
        default=os.environ.get("ARENA_PLUGIN_HOST", "0.0.0.0"),
        help="Bind address (env: ARENA_PLUGIN_HOST). Default: 0.0.0.0",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("ARENA_PLUGIN_PORT", "8000")),
        help="HTTP port (env: ARENA_PLUGIN_PORT). Default: 8000",
    )
    parser.add_argument(
        "--db",
        default=os.environ.get("ARENA_PLUGIN_DB", "arena_plugin_data.sqlite"),
        help="SQLite database path (env: ARENA_PLUGIN_DB).",
    )
    parser.add_argument(
        "--reload",
        action="store_true",
        help="Enable uvicorn reload (development only).",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=1,
        help="Number of uvicorn worker processes. Use 1 for single-DB SQLite stores.",
    )
    args = parser.parse_args(argv)

    os.environ["ARENA_PLUGIN_DB"] = args.db

    import uvicorn

    uvicorn.run(
        "arena_plugin.api:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
        workers=args.workers if not args.reload else 1,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
