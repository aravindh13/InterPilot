"""gmail.py: the real Gmail client. Only send.py may use it (CLAUDE.md rule 1).

One scope: gmail.send. The first login opens the browser; the token is saved in
private/gmail_token.json and is never printed, logged or put in an error message.
The mail is plain text, sent from the logged-in Gmail account (no From header).
"""

import base64
from email.message import EmailMessage

from outreach import google_login
from outreach.google_login import credentials
from outreach.send import GmailError

NoLogin = google_login.NoLogin          # send.py catches gmail.NoLogin
SCOPES = ["https://www.googleapis.com/auth/gmail.send"]
URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"
LOGIN_HINT = "log in on the Setup page, or: python -m outreach.send --login"


class Gmail:
    def __init__(self, session):
        self.session = session      # an AuthorizedSession (tests give a fake with .post)

    def send(self, *, to: str, subject: str, body: str, thread_id: str | None = None,
             in_reply_to: str | None = None) -> dict:
        """A follow-up passes the first mail's Message-ID, so Gmail puts it in the same thread."""
        msg = EmailMessage()
        msg["To"], msg["Subject"] = to, subject
        if in_reply_to:
            msg["In-Reply-To"] = msg["References"] = in_reply_to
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


def connect(settings, login: bool = False) -> Gmail:
    from google.auth.transport.requests import AuthorizedSession

    creds = credentials(settings.gmail_token_file, settings.gmail_credentials_file, SCOPES,
                        login, LOGIN_HINT)
    return Gmail(AuthorizedSession(creds))
