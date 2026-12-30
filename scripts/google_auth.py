#!/usr/bin/env python3
"""
scripts/google_auth.py — sign Chip in to its Google Workspace account (run by a person)
=======================================================================================
Run once over SSH, through a tunnel for port 8766 so your desktop browser
can reach the Pi's loopback listener:

  ssh -t -L 8766:127.0.0.1:8766 <user>@<pi> \\
      <workspace>/venv/bin/python3 <workspace>/scripts/google_auth.py

It prints a Google consent link; open it in your desktop browser, sign in as
GOOGLE_ACCOUNT and approve. The token is saved to config/google_token.json
(0600) only after Gmail confirms the signed-in address IS GOOGLE_ACCOUNT;
any other account and nothing is written (an older token is removed too).

Scopes: skills/google_client.SCOPES, with gmail.messages.modify. If Google
refuses that scope (invalid_scope), the script retries with gmail.modify and
says so. If Google shows "Error 400: invalid_scope" in the browser instead
of coming back here, press Ctrl-C and rerun with --fallback-modify.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
# Google may return the granted scopes in a different form than requested;
# don't let oauthlib treat that as an error — the grant is checked below.
os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")

from skills import google_client as gc  # noqa: E402

FALLBACK_NOTE = ("NOTE: Google rejected gmail.messages.modify (invalid_scope). Chip is using "
                 "gmail.modify instead. That scope can also trash mail; Chip's code never calls trash.")


def _consent(client, scopes):
    from google_auth_oauthlib.flow import InstalledAppFlow
    flow = InstalledAppFlow.from_client_secrets_file(client, scopes)
    return flow.run_local_server(
        host="127.0.0.1", port=8766, open_browser=False,
        access_type="offline", prompt="consent",
        authorization_prompt_message="{url}\n",
        success_message="Chip is authorized. You can close this tab.")


def main():
    fallback = "--fallback-modify" in sys.argv[1:]
    want = gc.account()
    if not want:
        sys.exit("ERROR: set GOOGLE_ACCOUNT in .env (the Workspace address Chip signs in as).")
    client = gc.client_path()
    if not os.path.exists(client):
        sys.exit(f"ERROR: OAuth client file missing: {client}")

    from googleapiclient.discovery import build

    scopes = gc.FALLBACK_SCOPES if fallback else gc.SCOPES
    print(f"Sign in as {want}. Open the link below in a browser on the machine running "
          f"the SSH tunnel (port 8766).", flush=True)
    if not fallback:
        print("If Google shows \"Error 400: invalid_scope\" instead of a consent screen, press "
              "Ctrl-C here and run the same command with --fallback-modify on the end.\n", flush=True)
    try:
        creds = _consent(client, scopes)
    except Exception as e:
        if "invalid_scope" not in str(e) or fallback:
            raise
        print("\n" + FALLBACK_NOTE + "\nRetrying with gmail.modify — open the new link.\n", flush=True)
        fallback, scopes = True, gc.FALLBACK_SCOPES
        creds = _consent(client, scopes)

    got = build("gmail", "v1", credentials=creds, cache_discovery=False) \
        .users().getProfile(userId="me").execute().get("emailAddress", "")
    if got.lower() != want.lower():
        try:
            os.remove(gc.token_path())          # never keep a token for the wrong account
        except FileNotFoundError:
            pass
        sys.exit(f"ERROR: signed in as {got}, expected {want}. No token was saved.")
    if not creds.refresh_token:
        sys.exit("ERROR: Google returned no refresh token. Run again (consent is forced).")

    granted = getattr(creds, "granted_scopes", None) or scopes
    granted = set(granted.split() if isinstance(granted, str) else granted)
    missing = [x.rsplit("/", 1)[-1] for x in scopes if x not in granted]

    gc.save_token(creds)
    try:
        os.remove(gc._flag_path())              # a fresh grant clears any revoked flag
    except FileNotFoundError:
        pass
    if fallback:
        print(FALLBACK_NOTE)
    if missing:
        print(f"WARNING: these scopes were not granted (unticked on the consent screen?): "
              f"{', '.join(missing)}. The tools that need them will fail; rerun to grant them.")
    print(f"OK: authorized as {got}")


if __name__ == "__main__":
    main()
