"""One Google login for both Gmail files: load the saved token, refresh it, or (login=True) open
the browser once. The token is never printed, logged or put in an error message."""

import os
from pathlib import Path


class NoLogin(Exception):
    """No usable Gmail login. The message never holds token text."""


class Offline(NoLogin):
    """Google could not be asked: the saved login may be fine."""


OFFLINE = ("Google could not be reached: check your internet connection and try again (your Gmail "
           "login is still saved)")


def credentials(token_file: Path, client_file: Path, scopes: list[str], login: bool | str, hint: str):
    """login: False = never open a browser; True = only if the saved login does not work;
    "again" = always (the user pressed the login button, maybe for another account)."""
    from google.auth.exceptions import GoogleAuthError, TransportError
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow

    token = Path(token_file)
    creds = None
    if token.exists() and login != "again":
        try:
            creds = Credentials.from_authorized_user_file(str(token), scopes)
            if not creds.valid and creds.refresh_token:
                creds.refresh(Request())
                _save(token, creds)
        except TransportError:          # no internet: the login itself may be fine
            raise Offline(OFFLINE) from None
        except (GoogleAuthError, ValueError, OSError):    # expired, refused or unreadable
            creds = None
    if creds is None or not creds.valid:
        if not login:
            raise NoLogin((f"the Gmail login is too old or was refused ({hint})" if token.exists()
                           else f"no Gmail login ({hint})"))
        client = Path(client_file)
        if not client.exists():
            raise NoLogin(f"the Google client file is missing: save it as {client}")
        flow = InstalledAppFlow.from_client_secrets_file(str(client), scopes)
        try:
            creds = flow.run_local_server(port=0, timeout_seconds=300)
        except Exception as e:          # closed, refused or 5 minutes without an answer
            raise NoLogin(f"the login was not finished ({type(e).__name__})") from None
        _save(token, creds)
    return creds


def _save(path: Path, creds) -> None:
    tmp = Path(path).with_suffix(".tmp")
    tmp.write_text(creds.to_json(), encoding="utf-8")
    os.replace(tmp, path)
