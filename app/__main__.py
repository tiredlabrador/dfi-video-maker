"""
Start the DFI Video Maker and open it in your browser.

    python3 -m app

Stops with Ctrl-C. Nothing it makes leaves your machine.
"""
from __future__ import annotations

import argparse
import http.client
import json
import shutil
import socket
import sys
import threading
import urllib.request
import webbrowser

from app.server import app_version, create_server

BANNER = """
  ┌────────────────────────────────────────────┐
  │  DFI Video Maker                           │
  │  {url:<42}│
  │                                            │
  │  Leave this window open while you work.    │
  │  Press Ctrl-C here when you're finished.   │
  └────────────────────────────────────────────┘
"""


def _first_free_port(host: str, preferred: int) -> int:
    """Use the usual port if it is free, otherwise let the system pick one."""
    with socket.socket() as probe:
        # Same setting the server itself uses, so a port that has only just
        # been released (by the previous run) counts as free, as it really is.
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((host, preferred))
            return preferred
        except OSError:
            return 0


def _already_running(host: str, port: int) -> str | None:
    """The version of the app already open on its usual port, or None if it isn't."""
    try:
        with urllib.request.urlopen(f"http://{host}:{port}/api/health", timeout=2) as reply:
            health = json.load(reply)
            return health.get("version", "older") if "brand_font" in health else None
    except (OSError, ValueError, TypeError, AttributeError, http.client.HTTPException):
        return None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Run the DFI Video Maker locally.")
    parser.add_argument("--port", type=int, default=8790)   # 8765 is used by Flare
    parser.add_argument("--no-browser", action="store_true",
                        help="Don't open a browser window automatically.")
    parser.add_argument("--verbose", action="store_true",
                        help="Log every request.")
    args = parser.parse_args(argv)

    missing = [tool for tool in ("ffmpeg", "ffprobe") if shutil.which(tool) is None]
    if missing:
        print(f"\n  {' and '.join(missing)} is not installed.\n"
              f"  On a Mac, install it with:  brew install ffmpeg\n",
              file=sys.stderr)
        return 1

    host = "127.0.0.1"
    running = _already_running(host, args.port)
    if running is not None:
        # A second copy would open elsewhere, where the browser remembers nothing.
        url = f"http://{host}:{args.port}/"
        if running != app_version():
            print("\n  There's a new version, but the old one is still open.\n"
                  "  Close its Terminal window, then run this again. Your track list is kept.\n")
            return 1
        print(f"\n  The DFI Video Maker is already open: {url}\n")
        if not args.no_browser:
            webbrowser.open(url)
        return 0
    server = create_server(host=host,
                           port=_first_free_port(host, args.port),
                           verbose=args.verbose)
    url = f"http://{host}:{server.server_address[1]}/"
    print(BANNER.format(url=url))

    if not args.no_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n  Stopped. Anything you downloaded is still in Downloads, and your track list is kept.\n")
    finally:
        server.shutdown()
        server.server_close()
        # Delete the working copies. Anything worth keeping has already been
        # downloaded; without this the temp folder grows every single run.
        server.render_service.cleanup()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
