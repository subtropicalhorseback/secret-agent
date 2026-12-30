"""
skills/google_client.py — Chip's Google credentials (OAuth, Internal app)
==========================================================================
Added 22 Nov 2026. One Workspace account (GOOGLE_ACCOUNT in .env), one
Internal OAuth app (config/google_client.json, a Desktop "installed" client),
one token (config/google_token.json). The token is created by a person
running scripts/google_auth.py over SSH — never by Chip.

  * SCOPES lives here and only here; the auth script imports it. A refresh
    uses the scopes recorded IN the token file, so a token granted with the
    fallback set keeps refreshing with the fallback set.
  * The token refreshes itself; a refreshed token is written back, 0600,
    atomically.
  * A revoked or expired grant (invalid_grant) sends ONE Signal alert through
    Chip's outbox — works from any process — and stays quiet until the next
    successful refresh clears the flag.

Note on scopes: gmail.messages.modify is the scope used (the Cloud
console lists it as "Update but not delete your emails"). If consent fails
with invalid_scope, the auth script falls back to gmail.modify (which CAN
trash; Chip never calls trash — see skills/google_tools.py) and says so
loudly. calendar.calendarlist.readonly was checked 22 Nov 2026 against
Google's Calendar API auth page.
"""
import json
import os
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
from chip_config import WORKSPACE  # noqa: E402

SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.messages.modify",
    "https://www.googleapis.com/auth/gmail.labels",
    "https://www.googleapis.com/auth/gmail.compose",
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/calendar.calendarlist.readonly",
    "https://www.googleapis.com/auth/drive",
]

MODIFY_SCOPE = "https://www.googleapis.com/auth/gmail.messages.modify"
FALLBACK_MODIFY_SCOPE = "https://www.googleapis.com/auth/gmail.modify"
# Used only if consent for SCOPES fails with invalid_scope (scripts/google_auth.py).
FALLBACK_SCOPES = [FALLBACK_MODIFY_SCOPE if x == MODIFY_SCOPE else x for x in SCOPES]

REVOKED_ALERT = "Google token revoked/expired; rerun scripts/google_auth.py"


def client_path():
    return os.getenv("CHIP_GOOGLE_CLIENT") or f"{WORKSPACE}/config/google_client.json"


def token_path():
    return os.getenv("CHIP_GOOGLE_TOKEN") or f"{WORKSPACE}/config/google_token.json"


def _flag_path():
    return os.getenv("CHIP_GOOGLE_REVOKED_FLAG") or f"{WORKSPACE}/data/google_revoked.flag"


class GoogleNotConnected(Exception):
    """No usable token: not signed in yet, or the grant was revoked."""


def account():
    """GOOGLE_ACCOUNT from the environment or .env."""
    v = os.getenv("GOOGLE_ACCOUNT")
    if v:
        return v.strip()
    try:
        for line in open(f"{WORKSPACE}/.env"):
            if line.strip().startswith("GOOGLE_ACCOUNT="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    except Exception:
        pass
    return ""


def env_setting(key, default=""):
    v = os.getenv(key)
    if v:
        return v.strip()
    try:
        for line in open(f"{WORKSPACE}/.env"):
            if line.strip().startswith(key + "="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    except Exception:
        pass
    return default


def save_token(creds, path=None):
    """Write the token 0600, atomically."""
    path = path or token_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    data = json.loads(creds.to_json())
    granted = getattr(creds, "granted_scopes", None)
    if granted:   # record what Google actually granted, so refreshes ask for exactly that
        data["scopes"] = granted.split() if isinstance(granted, str) else list(granted)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f)
    os.replace(tmp, path)
    os.chmod(path, 0o600)


def connected():
    return os.path.exists(token_path())


def _alert_revoked():
    """One alert per revocation; the flag is cleared by the next good refresh."""
    flag = _flag_path()
    if os.path.exists(flag):
        return False
    try:
        os.makedirs(os.path.dirname(flag), exist_ok=True)
        open(flag, "w").write(time.strftime("%Y-%m-%dT%H:%M:%S"))
    except Exception:
        pass
    try:
        from skills import outbox
        outbox.notify("google_revoked", REVOKED_ALERT, urgent=True, source="google_client")
    except Exception as e:
        print(f"⚠️ google revoked alert failed: {e}")
    return True


def _clear_revoked():
    try:
        os.remove(_flag_path())
    except FileNotFoundError:
        pass


def credentials():
    """Valid credentials, refreshed and persisted as needed.
    Raises GoogleNotConnected when there is no token or the grant is dead."""
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request
    from google.auth.exceptions import RefreshError
    path = token_path()
    if not os.path.exists(path):
        raise GoogleNotConnected("Google isn't connected yet — run scripts/google_auth.py over SSH.")
    creds = Credentials.from_authorized_user_file(path)   # the scopes the consent granted
    if creds.valid:
        return creds
    if not creds.refresh_token:
        _alert_revoked()
        raise GoogleNotConnected(REVOKED_ALERT)
    try:
        creds.refresh(Request())
    except RefreshError as e:
        if "invalid_grant" in str(e):
            _alert_revoked()
            raise GoogleNotConnected(REVOKED_ALERT)
        raise
    save_token(creds, path)
    _clear_revoked()
    return creds


def service(name, version):
    """A googleapiclient service for the signed-in account."""
    from googleapiclient.discovery import build
    return build(name, version, credentials=credentials(), cache_discovery=False)
