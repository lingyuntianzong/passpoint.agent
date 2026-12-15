"""CLI entry point to launch the PassPoint.agent Autonomous Web Server."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import webbrowser

import uvicorn


def main() -> None:
    parser = argparse.ArgumentParser(description="Launch PassPoint.agent Autonomous System")
    parser.add_argument("--host", default=os.environ.get("PASSPOINT_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("PASSPOINT_PORT", "8765")))
    parser.add_argument("--db", default=os.environ.get("PASSPOINT_DB_PATH", ""), help="Optional custom SQLite path")
    parser.add_argument("--root-path", default=os.environ.get("PASSPOINT_ROOT_PATH", ""), help="Optional reverse-proxy URL prefix")
    parser.add_argument("--open", action="store_true", help="Open browser automatically")
    args = parser.parse_args()

    url = f"http://{args.host}:{args.port}"
    print(f"PassPoint.agent Autonomous Server starting at {url}")
    if args.open:
        webbrowser.open(url)
    uvicorn_kwargs = {
        "host": args.host,
        "port": args.port,
        "log_level": "info",
        "proxy_headers": True,
        "forwarded_allow_ips": "*",
        "root_path": args.root_path,
    }
    if args.db:
        from .server import create_app
        app = create_app(Path(args.db))
        uvicorn.run(app, **uvicorn_kwargs)
    else:
        uvicorn.run("passpoint.server:app", **uvicorn_kwargs)


if __name__ == "__main__":
    main()
