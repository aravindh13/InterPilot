"""python -m outreach.dashboard  ->  http://127.0.0.1:8765 (this computer only)."""

import uvicorn

from outreach.dashboard.app import HOST, PORT, create_app

if __name__ == "__main__":
    # The host is fixed in code (never read from settings), so it can not listen on the network.
    print(f"InternPilot dashboard: http://{HOST}:{PORT}  (this computer only; Ctrl+C stops it)")
    uvicorn.run(create_app(), host=HOST, port=PORT, log_level="warning")
