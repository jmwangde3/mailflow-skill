"""Local Windows credential and HTTPS transport for the MailFlow skill."""
import getpass
import json
import re
import sys
import warnings
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

import win32cred
from pywintypes import error as WindowsError

TARGET = "MailFlow/PersonalSkill"
GENERIC = win32cred.CRED_TYPE_GENERIC


class Problem(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class Client:
    def __init__(self, origin, token):
        url = urlsplit(origin)
        if (url.scheme != "https" or not url.hostname or url.username is not None
                or url.path not in ("", "/") or url.query or url.fragment or "\\" in origin):
            raise Problem("Use the trusted HTTPS origin only, without /api or credentials.")
        if not re.fullmatch(r"mfat_[A-Za-z0-9_-]{43}", token):
            raise Problem("Invalid MailFlow token format.")
        self.origin = "https://" + url.netloc
        self.token = token
        self.opener = build_opener(NoRedirect())

    def call(self, path, method="GET", data=None, **params):
        url = self.origin + "/api/" + path
        if params:
            url += "?" + urlencode(params)
        headers = {"Authorization": "Bearer " + self.token, "Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(data).encode("utf-8")
        req = Request(url, data=data, headers=headers, method=method)
        try:
            with self.opener.open(req, timeout=35) as response:
                if response.headers.get_content_type() != "application/json":
                    raise Problem("Expected JSON. Check the server URL and proxy.")
                return json.load(response)
        except HTTPError as exc:
            hint = {401: "check token, expiry, server switch and proxy",
                    403: "check scopes and protected folders",
                    429: "rate limited, stop and wait"}.get(exc.code, "request failed")
            raise Problem(f"HTTP {exc.code}: {hint}") from None
        except (OSError, ValueError, HTTPException):
            raise Problem("Connection, TLS or JSON error.") from None

    def status(self):
        meta = self.call("api-tokens/self")
        if "read" not in meta["scopes"]:
            raise Problem("Missing read scope.")
        accounts = self.call("accounts")
        return dict(version=self.call("version")["version"], scopes=meta["scopes"],
                    expires=meta["expiresAt"], enabled=sum(a["enabled"] for a in accounts),
                    disabled=sum(not a["enabled"] for a in accounts),
                    sync_errors=sum(bool(a.get("sync_error")) for a in accounts if a["enabled"]))


def connect():
    try:
        record = win32cred.CredRead(TARGET, GENERIC)
    except WindowsError as exc:
        if exc.winerror == 1168:
            raise Problem("No local credential. Run client.py in your own terminal.") from None
        raise Problem(f"Credential Manager error {exc.winerror}") from None
    # pywin32 writes a Unicode string and returns its raw Windows UTF-16LE bytes.
    return Client(record["UserName"], record["CredentialBlob"].decode("utf-16-le"))


def setup():
    if not sys.stdin.isatty() or len(sys.argv) != 2:
        raise Problem("Usage in a private terminal: python client.py https://your-mailflow-host")
    warnings.simplefilter("error", getpass.GetPassWarning)
    print("Server:", sys.argv[1])
    token = getpass.getpass("Paste MailFlow API token (hidden), then press Enter: ").strip()
    client = Client(sys.argv[1], token)
    status = client.status()
    if set(status["scopes"]) - {"read", "organize"}:
        raise Problem("Create a dedicated token with read and optionally organize only.")
    win32cred.CredWrite(dict(Type=GENERIC, TargetName=TARGET, UserName=client.origin,
                             CredentialBlob=token,
                             Persist=win32cred.CRED_PERSIST_LOCAL_MACHINE))
    saved = connect()
    if saved.origin != client.origin or saved.token != token:
        raise Problem("Credential read-back failed.")
    print("Saved in Windows Credential Manager.", json.dumps(status))


if __name__ == "__main__":
    try:
        setup()
    except Problem as exc:
        sys.exit(str(exc))
    except (ValueError, EOFError, WindowsError, KeyError, getpass.GetPassWarning):
        sys.exit("Setup failed. Check the terminal, server and Windows Credential Manager.")
