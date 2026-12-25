"""gmail_read.py: read-only Gmail, for inbox.py. It has its own login (scope gmail.readonly,
token private/gmail_read_token.json) and only ever makes GET calls: it cannot send, delete or
change labels. It asks for message HEADERS only (format=metadata): no mail text is ever fetched,
so none can be saved. The token is never printed or logged.
"""

from datetime import date

from outreach import google_login
from outreach.google_login import credentials

NoLogin, Offline = google_login.NoLogin, google_login.Offline     # inbox.py catches these
SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]
BASE = "https://gmail.googleapis.com/gmail/v1/users/me"
LOGIN_HINT = "log in on the Setup page, or: python -m outreach.inbox --login"
HEADERS = ["From", "Message-ID", "X-Failed-Recipients"]


class ReadError(Exception):
    def __init__(self, status: int, message: str = ""):
        super().__init__(f"Gmail read error {status}: {message}")
        self.status = status


def _msg(m: dict) -> dict:
    h = {x["name"].lower(): x["value"] for x in m.get("payload", {}).get("headers", [])}
    return {"id": m["id"], "thread_id": m.get("threadId"), "labels": m.get("labelIds", []),
            "from": h.get("from", ""), "message_id": h.get("message-id"),
            "failed": [a.strip().lower() for a in h.get("x-failed-recipients", "").split(",")
                       if a.strip()],
            "ms": int(m.get("internalDate", 0))}


class Reader:
    def __init__(self, session):
        self.session = session      # an AuthorizedSession (tests give a fake with .get)

    def _get(self, path: str, **params) -> dict:
        r = self.session.get(BASE + path, params=params, timeout=30)
        if r.status_code != 200:
            try:
                why = r.json()["error"]["message"]
            except (ValueError, KeyError, TypeError):
                why = "no message"
            raise ReadError(r.status_code, why)
        return r.json()

    def thread(self, thread_id: str) -> list[dict]:
        """Headers of every message in one thread, oldest first."""
        d = self._get(f"/threads/{thread_id}", format="metadata", metadataHeaders=HEADERS)
        return [_msg(m) for m in d.get("messages", [])]

    def bounces(self, after: date) -> list[dict]:
        """Headers of mail from mailer-daemon / postmaster since `after` (newest 200)."""
        d = self._get("/messages", q=f"from:(mailer-daemon OR postmaster) after:{after:%Y/%m/%d}",
                      maxResults=200)
        return [_msg(self._get(f"/messages/{x['id']}", format="metadata",
                               metadataHeaders=HEADERS)) for x in d.get("messages", [])]


def connect_read(settings, login: bool = False) -> Reader:
    from google.auth.transport.requests import AuthorizedSession

    creds = credentials(settings.gmail_read_token_file, settings.gmail_credentials_file, SCOPES,
                        login, LOGIN_HINT)
    return Reader(AuthorizedSession(creds))
