"""A throwaway texzel-server for the end to end test. Run by the fixture with the server's own Python: `server_main.py <folder>`. It makes a sqlite database
and a vault under the folder, an owner and a token, serves on a free local port, and prints one line of JSON (`url`, `token`) when it is ready. It never reads the
real config.yaml, never touches the real database, and never calls the speech box (no workers run: a recording waits to be processed, which is all the test needs)."""

from __future__ import annotations

import json
import socket
import sys
import threading
import time
from pathlib import Path

import uvicorn

from texzel_server import auth
from texzel_server.app import create_app
from texzel_server.db import Person, make_sessionmaker
from tests.conftest import make_cfg


def main() -> None:
    root = Path(sys.argv[1])
    root.mkdir(parents=True, exist_ok=True)
    cfg = make_cfg(root)
    S = make_sessionmaker(cfg.database_url)
    with S() as s:
        s.add(Person(name="Owner", is_owner=True))
        token = auth.create_token(s, "e2e owner")
        s.commit()
    app = create_app(cfg, S, start_workers=False)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.05)
    print(json.dumps({"url": f"http://127.0.0.1:{port}", "token": token}), flush=True)
    thread.join()


if __name__ == "__main__":
    main()
