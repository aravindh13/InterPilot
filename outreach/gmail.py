"""gmail.py: the real Gmail client. Only send.py may use it (CLAUDE.md rule 1).

One scope: gmail.send. The first login opens the browser; the token is saved in
private/gmail_token.json and is never printed, logged or put in an error message.
The mail is plain text, sent from the logged-in Gmail account (no From header).
"""

import base64
import os
from email.message import EmailMessage
from pathlib import Path

from outreach.send import GmailError

SCOPES = ["https://www.googleapis.com/auth/gmail.send"]
URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"
LOGIN_HINT = "run python -m outreach.send --test-to-self to log in"


class NoLogin(Exception):
    """No usable Gmail login. The message never holds token text."""


class Gmail:
    def __init__(self, session):
        self.session = session      # an AuthorizedSession (tests give a fake with .post)

    def send(self, *, to: str, subject: str, body: str, thread_id: str | None = None) -> dict:
        msg = EmailMessage()
        msg["To"], msg["Subject"] = to, subject
        msg.set_content(body)
        payload = {"raw": base64.urlsafe_b64encode(msg.as_bytes()).decode()}
        if thread_id:
            payload["threadId"] = thread_id
        r = self.session.post(URL, json=payload, timeout=30)
        if r.status_code != 200:
            try:
                why = r.json()["error"]["message"]
            except (ValueError, KeyError, TypeError):
                why = "no message"
            raise GmailError(r.status_code, why)
        data = r.json()
        return {"id": data.get("id"), "threadId": data.get("threadId")}


def _save(path: Path, creds) -> None:
    tmp = Path(path).with_suffix(".tmp")
    tmp.write_text(creds.to_json(), encoding="utf-8")
    os.replace(tmp, path)


def connect(settings, login: bool = False) -> Gmail:
    from google.auth.exceptions import GoogleAuthError
    from google.auth.transport.requests import AuthorizedSession, Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow

    token = Path(settings.gmail_token_file)
    creds = None
    if token.exists():
        try:
            creds = Credentials.from_authorized_user_file(str(token), SCOPES)
            if not creds.valid and creds.refresh_token:
                creds.refresh(Request())
                _save(token, creds)
        except (GoogleAuthError, ValueError, OSError):    # expired, refused or unreadable
            creds = None
    if creds is None or not creds.valid:
        if not login:
            raise NoLogin(f"no Gmail login ({LOGIN_HINT})")
        cred_file = Path(settings.gmail_credentials_file)
        if not cred_file.exists():
            raise NoLogin(f"the Google client file is missing: save it as {cred_file}")
        creds = InstalledAppFlow.from_client_secrets_file(str(cred_file), SCOPES
                                                          ).run_local_server(port=0)
        _save(token, creds)
    return Gmail(AuthorizedSession(creds))
