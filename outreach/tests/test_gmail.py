"""Phase 9: the real Gmail client with a fake HTTP session and fake Google login. No network."""

import base64
import email
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from google.auth.exceptions import RefreshError, TransportError
from google.oauth2.credentials import Credentials

from outreach import gmail
from outreach.send import GmailError

SECRET = "SECRET-TOKEN-TEXT"


class Session:
    def __init__(self, status=200, body=None):
        self.status, self.body, self.posts = status, body or {"id": "g1", "threadId": "t1"}, []

    def post(self, url, json=None, timeout=None):
        self.posts.append((url, json, timeout))
        return SimpleNamespace(status_code=self.status, json=lambda: self.body)


def sent(session):
    return email.message_from_bytes(base64.urlsafe_b64decode(session.posts[0][1]["raw"]))


def test_mail_is_plain_text_from_the_logged_in_account():
    s = Session()
    out = gmail.Gmail(s).send(to="a@co.example", subject="Paid intern for x",
                              body="Hi team,\n\nLine two.\n\nAsha\n9999922222")
    assert out == {"id": "g1", "threadId": "t1"}
    url, payload, timeout = s.posts[0]
    assert url.endswith("/users/me/messages/send") and timeout == 30 and "threadId" not in payload
    m = sent(s)
    assert (m["To"], m["Subject"], m["From"]) == ("a@co.example", "Paid intern for x", None)
    assert not m.is_multipart() and m.get_content_type() == "text/plain"
    assert m.get_payload().strip() == "Hi team,\n\nLine two.\n\nAsha\n9999922222"


def test_thread_id_only_when_given_and_non_ascii_survives():
    s = Session()
    gmail.Gmail(s).send(to="a@co.example", subject="Hi", body="Café ✓", thread_id="t9")
    assert s.posts[0][1]["threadId"] == "t9"
    assert sent(s).get_payload(decode=True).decode("utf-8").strip() == "Café ✓"


@pytest.mark.parametrize("code", [429, 500, 403])
def test_errors_become_gmail_error_with_googles_message(code):
    s = Session(code, {"error": {"message": "Rate limit"}})
    with pytest.raises(GmailError) as e:
        gmail.Gmail(s).send(to="a@co.example", subject="s", body="b")
    assert e.value.status == code and "Rate limit" in str(e.value)


def test_only_the_send_scope():
    assert gmail.SCOPES == ["https://www.googleapis.com/auth/gmail.send"]


def settings(tmp_path, creds_file=True):
    cf = tmp_path / "cred.json"
    if creds_file:
        cf.write_text("{}", encoding="utf-8")
    return SimpleNamespace(gmail_token_file=tmp_path / "token.json", gmail_credentials_file=cf)


def creds(expired=False):
    return Credentials(token=SECRET, refresh_token="r", client_id="c", client_secret="s",
                       token_uri="https://oauth2.googleapis.com/token",
                       expiry=datetime.now(UTC).replace(tzinfo=None) + timedelta(hours=-1 if expired else 1))


class Flow:
    ran = 0

    @classmethod
    def from_client_secrets_file(cls, path, scopes):
        assert scopes == gmail.SCOPES
        return cls()

    def run_local_server(self, port, timeout_seconds):
        Flow.ran += 1
        return creds()


def test_no_login_without_a_token_opens_no_browser(tmp_path, monkeypatch):
    monkeypatch.setattr("google_auth_oauthlib.flow.InstalledAppFlow", Flow)
    Flow.ran = 0
    with pytest.raises(gmail.NoLogin, match="--login"):
        gmail.connect(settings(tmp_path))
    assert Flow.ran == 0
    with pytest.raises(gmail.NoLogin, match="missing"):
        (tmp_path / "b").mkdir()
        gmail.connect(settings(tmp_path / "b", creds_file=False), login=True)


def test_login_saves_the_token_and_never_shows_it(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("google_auth_oauthlib.flow.InstalledAppFlow", Flow)
    s = settings(tmp_path)
    assert isinstance(gmail.connect(s, login=True), gmail.Gmail)
    assert json.loads(s.gmail_token_file.read_text(encoding="utf-8"))["token"] == SECRET
    out = capsys.readouterr()
    assert SECRET not in out.out + out.err
    Flow.ran = 0
    gmail.connect(s)                               # the saved token works: no second login
    assert Flow.ran == 0


def test_a_refused_refresh_is_no_login_without_the_token_text(tmp_path, monkeypatch):
    s = settings(tmp_path)
    s.gmail_token_file.write_text(creds(expired=True).to_json(), encoding="utf-8")

    def refuse(self, request):
        raise RefreshError(f"invalid_grant {SECRET}")
    monkeypatch.setattr(Credentials, "refresh", refuse)
    with pytest.raises(gmail.NoLogin) as e:
        gmail.connect(s)
    assert SECRET not in str(e.value) and e.value.__cause__ is None


def test_no_internet_is_not_a_missing_login(tmp_path, monkeypatch):                  # B9
    monkeypatch.setattr("google_auth_oauthlib.flow.InstalledAppFlow", Flow)
    s = settings(tmp_path)
    s.gmail_token_file.write_text(creds(expired=True).to_json(), encoding="utf-8")

    def offline(self, request):
        raise TransportError(f"no route {SECRET}")
    monkeypatch.setattr(Credentials, "refresh", offline)
    Flow.ran = 0
    for login in (False, True):
        with pytest.raises(gmail.NoLogin, match="check your internet") as e:
            gmail.connect(s, login=login)
        assert SECRET not in str(e.value)
    assert Flow.ran == 0
    gmail.connect(s, login="again")                 # the button opens Google in any case
    assert Flow.ran == 1
