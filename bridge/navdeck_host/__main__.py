"""``python -m navdeck_host`` (run from bridge/): the API host for the Windows app.

    --port N          0 = any free port (default); the URL goes into api.json
    --mode M          auto | own | attach (see core.Host)
    --parent-pid P    exit when process P (the app) is gone
    --api-file PATH   default %LOCALAPPDATA%\\NavDeck\\api.json

The token comes from the environment variable NAVDECK_API_TOKEN (the app sets it; never on
the command line, where other users' processes could read it), else it is generated. Either
way it is written to api.json with the URL, so a client started later can find the host.
"""
from __future__ import annotations

import argparse
import logging
import logging.handlers
import os
import secrets
import sys
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
if str(HERE) not in sys.path:  # bridge/ on sys.path (bridge.py, layouts.py, i18n.py)
    sys.path.insert(0, str(HERE))

from .core import Host, Paths, pid_alive, remove_api_file, write_api_file  # noqa: E402
from .server import ApiServer  # noqa: E402

log = logging.getLogger("navdeck.host")


def _setup_logging(path: Path, verbose: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    h = logging.handlers.RotatingFileHandler(path, maxBytes=1_000_000, backupCount=1,
                                             encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    root = logging.getLogger("navdeck")
    root.addHandler(h)
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    if sys.stderr is not None:
        root.addHandler(logging.StreamHandler())


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="navdeck_host")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--mode", choices=("auto", "own", "attach"), default="auto")
    ap.add_argument("--parent-pid", type=int, default=0)
    ap.add_argument("--api-file", type=Path, default=None)
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args(argv)

    paths = Paths.default()
    _setup_logging(paths.host_log, args.verbose)
    token = os.environ.pop("NAVDECK_API_TOKEN", "") or secrets.token_urlsafe(32)
    host = Host(paths, mode=args.mode, dev_build=True)  # a dev checkout builds its APK
    server = ApiServer(host, token, args.port)
    api_file = args.api_file or paths.api_file
    stop = threading.Event()

    def shutdown() -> None:
        stop.set()
        threading.Thread(target=server.shutdown, daemon=True).start()

    host.request_shutdown = shutdown  # type: ignore[attr-defined]
    host.start()
    threading.Thread(target=host.run_poller, name="poll", daemon=True).start()
    if args.parent_pid:
        def watch() -> None:
            while not stop.wait(2.0):
                if not pid_alive(args.parent_pid):
                    log.info("parent %s is gone, exiting", args.parent_pid)
                    shutdown()
                    return
        threading.Thread(target=watch, name="parent", daemon=True).start()
    if not write_api_file(api_file, server.url, token, os.getpid()):
        log.info("another host owns %s; not replacing it", api_file)
    log.info("NavDeck host on %s (mode %s, pid %s)", server.url, host.mode, os.getpid())
    print(f"NAVDECK_HOST_READY {server.url}", flush=True)
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        host.stop()
        server.server_close()
        remove_api_file(api_file, os.getpid())
        log.info("NavDeck host stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
