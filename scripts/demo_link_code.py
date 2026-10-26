"""Print a one-time Telegram link code for a demo persona (`make link-code WHO=alice@demo.test`).

Logs in at the control plane as the persona (password: DEMO_PERSONA_PASSWORD from .env), then
creates a link code. Prints only the code and its expiry; never the password or any token.
Standard library only. Refuses any email outside @demo.test.
"""

import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

API = "http://localhost:8000"
ROOT = Path(__file__).resolve().parent.parent


def read_env_value(name: str) -> str:
    path = ROOT / ".env"
    if not path.exists():
        raise SystemExit("error: .env not found; run ./scripts/setup.sh first")
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if line.startswith(f"{name}="):
            value = line.partition("=")[2].strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            return value
    return ""


def post(path: str, body: dict[str, str], token: str | None = None) -> dict[str, object]:
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(
        API + path, data=json.dumps(body).encode(), headers=headers, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.load(resp)
    except urllib.error.HTTPError as exc:  # status only: never echo response bodies
        raise SystemExit(f"error: POST {path} returned HTTP {exc.code}") from None
    except urllib.error.URLError as exc:
        raise SystemExit(f"error: cannot reach {API} ({exc.reason}); is the stack up?") from None
    if not isinstance(data, dict):
        raise SystemExit(f"error: unexpected response from {path}")
    return data


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: demo_link_code.py <email>@demo.test", file=sys.stderr)
        return 2
    email = sys.argv[1].strip().lower()
    if not email.endswith("@demo.test"):
        print("error: only @demo.test personas are supported", file=sys.stderr)
        return 2
    password = read_env_value("DEMO_PERSONA_PASSWORD")
    if not password:
        print("error: DEMO_PERSONA_PASSWORD is not set in .env", file=sys.stderr)
        return 1

    token = post("/auth/login", {"email": email, "password": password}).get("access_token")
    if not isinstance(token, str) or not token:
        raise SystemExit("error: login did not return an access token")
    data = post("/me/link-codes", {"channel": "telegram"}, token)
    code, expires = data.get("code"), data.get("expires_at")
    if not isinstance(code, str) or not code:
        raise SystemExit("error: no link code in the response")
    print(f"code: {code}")
    print(f"expires: {expires}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
