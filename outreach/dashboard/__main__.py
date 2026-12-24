"""python -m outreach.dashboard [--open]  ->  http://127.0.0.1:8765 (this computer only).

--open (start.bat uses it) also opens the browser. If the dashboard is already running it only
opens the browser."""

import socket
import sqlite3
import sys
import threading
import webbrowser

from outreach.config import ConfigError
from outreach.dashboard.app import HOST, PORT

URL = f"http://{HOST}:{PORT}"


def running() -> bool:
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex((HOST, PORT)) == 0


def main(argv: list[str]) -> None:
    import uvicorn

    from outreach.dashboard.app import create_app
    if running():
        print(f"Already running: {URL}")
        if "--open" in argv:
            webbrowser.open(URL)
        return
    try:
        app = create_app()
    except (ConfigError, sqlite3.Error, OSError) as e:
        sys.exit(f"InternPilot cannot start. {e}\nCorrect it, then start again.")
    if "--open" in argv:
        threading.Timer(1.5, webbrowser.open, [URL]).start()
    # The host is fixed in code (never read from settings), so it can not listen on the network.
    print(f"InternPilot dashboard: {URL}  (this computer only; close this window to stop it)")
    uvicorn.run(app, host=HOST, port=PORT, log_level="warning")


if __name__ == "__main__":
    main(sys.argv[1:])
