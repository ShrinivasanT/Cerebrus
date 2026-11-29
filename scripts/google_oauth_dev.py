"""One-time Google OAuth for development against your own Drive (`make oauth-dev`).

Runs the installed-app (loopback) flow: opens your browser, you approve read-only Drive access,
and the authorized-user JSON is saved to secrets/google-oauth-token.json (mode 0600). The brain
containers read it as /run/secrets/google-oauth-token.json (./secrets is mounted read-only).
Never prints tokens.

Needs a Desktop-app OAuth client JSON at GOOGLE_OAUTH_CLIENT_FILE (env, then .env, then the
default secrets/google-oauth-client.json). See docs/guide/configuration.html, "Your own Drive".
"""

import os
import sys
from pathlib import Path

from google_auth_oauthlib.flow import InstalledAppFlow

ROOT = Path(__file__).resolve().parent.parent
SCOPES = ["https://www.googleapis.com/auth/drive.readonly"]
DEFAULT_CLIENT_FILE = "secrets/google-oauth-client.json"
TOKEN_FILE = ROOT / "secrets" / "google-oauth-token.json"


def env_value(name: str) -> str | None:
    """Value of NAME from the process environment, falling back to .env."""
    if os.environ.get(name):
        return os.environ[name]
    path = ROOT / ".env"
    if not path.exists():
        return None
    for raw in path.read_text().splitlines():
        key, sep, value = raw.strip().partition("=")
        if sep and key.strip() == name:
            return value.strip().strip("\"'") or None
    return None


def main() -> int:
    client_file = Path(env_value("GOOGLE_OAUTH_CLIENT_FILE") or DEFAULT_CLIENT_FILE)
    if not client_file.is_absolute():
        client_file = ROOT / client_file
    if not client_file.is_file():
        print(f"error: OAuth client file not found: {client_file}", file=sys.stderr)
        print(
            "Create a Desktop-app OAuth client and download its JSON there "
            "(docs/guide/configuration.html, "Your own Drive").",
            file=sys.stderr,
        )
        return 1

    flow = InstalledAppFlow.from_client_secrets_file(str(client_file), SCOPES)
    # Loopback redirect on a free port; a browser window opens for consent.
    creds = flow.run_local_server(port=0, prompt="consent", access_type="offline")
    if not creds.refresh_token:
        print(
            "error: Google returned no refresh token. Remove this app at "
            "myaccount.google.com/permissions and run again.",
            file=sys.stderr,
        )
        return 1

    TOKEN_FILE.parent.mkdir(mode=0o700, exist_ok=True)
    # Create with 0600 from the start so the token is never briefly world-readable.
    fd = os.open(TOKEN_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(creds.to_json())
    TOKEN_FILE.chmod(0o600)

    print(f"Saved the authorized-user token to {TOKEN_FILE.relative_to(ROOT)} (mode 600).")
    print("Next steps:")
    print("  1. Set GOOGLE_DRIVE_MODE=oauth in .env")
    print("  2. docker compose up -d brain-worker brain-scheduler")
    print("  3. Create a source: POST /admin/sources with type google_drive")
    print("     (a backfill starts automatically when it is enabled)")
    print("In Google's Testing status the refresh token expires after 7 days; re-run this then.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
