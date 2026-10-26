"""End-to-end smoke test against the running stack (`make smoke`).

Prints one PASS/FAIL/SKIP line per check and exits non-zero on any FAIL. Never prints tokens,
passwords or secret values. Needs only the standard library and httpx.

Phase 3 checks: brain-api readiness and auth, RLS fail-closed, and (demo mode) `search-as`
for three personas.

Phase 4 checks: channel-gateway and agent health, and (TELEGRAM_MODE=fake) a chat round trip
through `channel_gateway.cli say`: unlinked, /link, linked, /unlink.

Phase 5 checks (TELEGRAM_MODE, COMPOSIO_MODE and AGENT_LLM_BACKEND all fake): tools through
`/tool`, connect, an approval that executes exactly once, a repeated press that does nothing, and
a rejected write that never runs. Writes are counted in the agent's fake Composio log.

Phase 6 checks (API only; each one restores what it changed): the dashboard serves the SPA and
proxies /api (and blocks /api/internal), cookie-session login, password signup then approve,
a telegram.mode change reaching channel-gateway (waits up to 60 s), a vault secret never returned,
a tool policy that restricts github to admins (alice is refused, then restored), usage answers,
and a chat message producing a trace with agent.message and brain.search spans. Checks that need
fake modes skip otherwise.

Env: SMOKE_SKIP_LLM=1 skips the LLM check. The demo-ingestion check only runs when .env has
GOOGLE_DRIVE_MODE=fake (or unset).
"""

import contextlib
import json
import os
import re
import secrets
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parent.parent
API = "http://localhost:8000"
RABBIT_MGMT = "http://localhost:15672"
MINIO_CONSOLE = "http://localhost:9001"
EVENT_RECEIVER = "http://localhost:8080"
DASHBOARD = "http://localhost:3000"
SECRET_NAME = "smoke.test"
ONE_SHOTS = {"db-roles", "migrate", "minio-init", "obs-init"}
DEMO_MANIFEST = ROOT / "infra" / "demo" / "drive" / "manifest.json"
SEARCH_TIMEOUT_S = 60
ROBOT_QUERY = "robot arm gripper torque"
DEMO_SOURCE_NAME = "Demo Drive"
DEMO_EXPECTED = {"indexed": 7, "skipped": 2}  # infra/demo/drive corpus, full backfill
DEMO_TIMEOUT_S = 90

results: list[tuple[str, str, str]] = []


def record(status: str, name: str, detail: str = "") -> None:
    results.append((status, name, detail))
    suffix = f" - {detail}" if detail else ""
    print(f"{status:<4} {name}{suffix}", flush=True)


class Skip(Exception):
    pass


def check(name: str, fn: Callable[[], str | None]) -> bool:
    """Run one check. fn returns an optional detail string, raises Skip, or fails by raising."""
    try:
        detail = fn() or ""
    except Skip as exc:
        record("SKIP", name, str(exc))
        return True
    except Exception as exc:  # report, never crash the run
        record("FAIL", name, f"{type(exc).__name__}: {exc}"[:300])
        return False
    record("PASS", name, detail)
    return True


def load_env() -> dict[str, str]:
    env: dict[str, str] = {}
    path = ROOT / ".env"
    if not path.exists():
        raise SystemExit("error: .env not found; run ./scripts/setup.sh first")
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        env[key.strip()] = value
    return env


def compose(
    *args: str, stdin: str | None = None, timeout: int = 90
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", "compose", *args],
        cwd=ROOT,
        input=stdin,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def exec_in_control_plane(script: str, timeout: int = 90) -> str:
    """Run a Python script (sent on stdin) in the control-plane container; return its last line."""
    proc = compose("exec", "-T", "control-plane", "python", "-", stdin=script, timeout=timeout)
    lines = proc.stdout.strip().splitlines()
    if proc.returncode != 0 or not lines:
        # stderr may carry a traceback; keep only its final line, never the script text.
        tail = (proc.stderr.strip().splitlines() or ["no output"])[-1]
        raise RuntimeError(f"container script failed (exit {proc.returncode}): {tail}"[:300])
    return lines[-1]


def exec_in_brain(*args: str, timeout: int = 60) -> str:
    """Run a command in the brain-worker container; return stdout. Never echoes stderr bodies."""
    proc = compose("exec", "-T", "brain-worker", *args, timeout=timeout)
    if proc.returncode != 0:
        tail = (proc.stderr.strip().splitlines() or ["no output"])[-1]
        raise RuntimeError(f"brain-worker command failed (exit {proc.returncode}): {tail}"[:300])
    return proc.stdout


def parse_json_output(text: str) -> object:
    """Parse JSON from CLI output, tolerating log lines before the document."""
    start = min((i for i in (text.find("["), text.find("{")) if i >= 0), default=-1)
    if start < 0:
        raise RuntimeError("no JSON in command output")
    return json.loads(text[start:])


# --- checks ----------------------------------------------------------------------------------


def check_healthz() -> str:
    r = httpx.get(f"{API}/healthz", timeout=10)
    r.raise_for_status()
    return ""


def check_readyz() -> str:
    r = httpx.get(f"{API}/readyz", timeout=15)
    r.raise_for_status()
    body = r.json()
    checks = body.get("checks", {})
    bad = {k: v for k, v in checks.items() if v != "ok"}
    if not checks or bad:
        raise RuntimeError(f"not ready: {bad or body}")
    return ", ".join(sorted(checks))


def check_rabbit(env: dict[str, str]) -> str:
    auth = (env["RABBITMQ_USER"], env["RABBITMQ_PASSWORD"])
    r = httpx.get(f"{RABBIT_MGMT}/api/health/checks/alarms", auth=auth, timeout=10)
    r.raise_for_status()
    if r.json().get("status") != "ok":
        raise RuntimeError("alarms present")
    return ""


def check_minio_console() -> str:
    r = httpx.get(MINIO_CONSOLE, timeout=10, follow_redirects=True)
    if r.status_code >= 500:
        raise RuntimeError(f"HTTP {r.status_code}")
    return ""


def check_compose_health() -> str:
    proc = compose("ps", "-a", "--format", "json")
    if proc.returncode != 0:
        raise RuntimeError("docker compose ps failed")
    text = proc.stdout.strip()
    rows = json.loads(text) if text.startswith("[") else [json.loads(x) for x in text.splitlines()]
    if not rows:
        raise RuntimeError("no services found")
    bad: list[str] = []
    for row in rows:
        svc, state, health = row.get("Service"), row.get("State"), row.get("Health")
        if svc in ONE_SHOTS:
            ok = state == "exited" and row.get("ExitCode") == 0
        else:
            ok = state == "running" and health in ("healthy", "", None)
        if not ok:
            bad.append(f"{svc}={state}/{health or '-'}")
    if bad:
        raise RuntimeError("unhealthy: " + ", ".join(bad))
    return f"{len(rows)} services"


def check_event_receiver_health() -> str:
    r = httpx.get(f"{EVENT_RECEIVER}/healthz", timeout=10)
    r.raise_for_status()
    return ""


def check_brain_ready(service: str) -> str:
    probe = "import urllib.request as u; u.urlopen('http://127.0.0.1:8001/readyz', timeout=4)"
    proc = compose("exec", "-T", service, "python", "-c", probe, timeout=30)
    if proc.returncode != 0:
        tail = (proc.stderr.strip().splitlines() or ["no output"])[-1]
        raise RuntimeError(f"/readyz failed: {tail}"[:300])
    return ""


def check_service_healthz(service: str, port: int) -> str:
    probe = f"import urllib.request as u; u.urlopen('http://127.0.0.1:{port}/healthz', timeout=4)"
    proc = compose("exec", "-T", service, "python", "-c", probe, timeout=30)
    if proc.returncode != 0:
        tail = (proc.stderr.strip().splitlines() or ["no output"])[-1]
        raise RuntimeError(f"/healthz failed: {tail}"[:300])
    return ""


def check_unsigned_webhook() -> str:
    r = httpx.post(f"{EVENT_RECEIVER}/webhooks/google_drive", content=b"{}", timeout=10)
    if r.status_code != 401:
        raise RuntimeError(f"expected 401, got HTTP {r.status_code}")
    return "unsigned request rejected"


def demo_source_counts() -> dict[str, int] | None:
    """Counts of the demo source from `brain.cli status`, or None if it is not listed yet."""
    rows = parse_json_output(exec_in_brain("python", "-m", "brain.cli", "status"))
    if not isinstance(rows, list):
        raise RuntimeError("status output is not a list")
    for row in rows:
        if row.get("name") == DEMO_SOURCE_NAME and row.get("type") == "google_drive":
            return {k: int(v) for k, v in row.get("counts", {}).items()}
    return None


def check_demo_ingestion(env: dict[str, str]) -> str:
    mode = env.get("GOOGLE_DRIVE_MODE", "") or "fake"
    if mode != "fake":
        raise Skip(f"GOOGLE_DRIVE_MODE={mode}")
    deadline = time.monotonic() + DEMO_TIMEOUT_S
    counts: dict[str, int] | None = None
    while True:
        counts = demo_source_counts()
        if counts and all(counts.get(k) == v for k, v in DEMO_EXPECTED.items()):
            break
        if time.monotonic() >= deadline:
            seen = "source missing" if counts is None else f"counts={counts}"
            raise RuntimeError(f"not indexed within {DEMO_TIMEOUT_S}s ({seen})")
        time.sleep(3)
    out = exec_in_brain("python", "-m", "brain.cli", "search-debug", "robot arm gripper torque")
    results_ = parse_json_output(out)
    if not isinstance(results_, list) or not results_:
        raise RuntimeError("search-debug returned no results")
    first = results_[0].get("external_id")
    if first != "doc_robot_arm":
        raise RuntimeError(f"top result is {first!r}, expected 'doc_robot_arm'")
    return f"indexed={counts['indexed']} skipped={counts['skipped']}, top hit doc_robot_arm"


RLS_SCRIPT = """
import asyncio, os
import asyncpg

async def main() -> str:
    # The control plane's own credentials; it has no grant on brain.chunks.
    url = os.environ["DATABASE_URL"].replace("postgresql+asyncpg://", "postgresql://")
    conn = await asyncpg.connect(url)
    try:
        try:
            await conn.fetchval("SELECT count(*) FROM brain.chunks")
        except asyncpg.InsufficientPrivilegeError:
            return "denied"
        return "readable"
    finally:
        await conn.close()

print(asyncio.run(main()))
"""


def check_control_plane_cannot_read_chunks() -> str:
    outcome = exec_in_control_plane(RLS_SCRIPT)
    if outcome != "denied":
        raise RuntimeError(f"control_plane role can read brain.chunks ({outcome})")
    return "permission denied for brain.chunks"


def check_brain_api_ready() -> str:
    probe = "import urllib.request as u; u.urlopen('http://127.0.0.1:8002/readyz', timeout=4)"
    proc = compose("exec", "-T", "brain-api", "python", "-c", probe, timeout=30)
    if proc.returncode != 0:
        tail = (proc.stderr.strip().splitlines() or ["no output"])[-1]
        raise RuntimeError(f"/readyz failed: {tail}"[:300])
    return ""


UNAUTH_SEARCH_SCRIPT = """
import urllib.error, urllib.request
req = urllib.request.Request(
    "http://127.0.0.1:8002/v1/search",
    data=b'{"query": "x", "user_id": null}',
    headers={"Content-Type": "application/json"},
    method="POST",
)
try:
    urllib.request.urlopen(req, timeout=5)
    print("status=200")
except urllib.error.HTTPError as exc:
    print(f"status={exc.code}")
"""


def check_brain_api_requires_token() -> str:
    proc = compose("exec", "-T", "brain-api", "python", "-c", UNAUTH_SEARCH_SCRIPT, timeout=30)
    if proc.returncode != 0:
        tail = (proc.stderr.strip().splitlines() or ["no output"])[-1]
        raise RuntimeError(f"probe failed: {tail}"[:300])
    out = proc.stdout.strip()
    if out != "status=401":
        raise RuntimeError(f"expected 401, got {out or 'no output'}")
    return "unauthenticated search rejected"


BRAIN_SEARCH_RLS_SCRIPT = """
import asyncio, os
import asyncpg

async def main() -> str:
    url = os.environ["DATABASE_URL"].replace("postgresql+asyncpg://", "postgresql://")
    conn = await asyncpg.connect(url)
    try:
        return "count=" + str(await conn.fetchval("SELECT count(*) FROM brain.chunks"))
    finally:
        await conn.close()

print(asyncio.run(main()))
"""


def check_brain_search_rls() -> str:
    proc = compose("exec", "-T", "brain-api", "python", "-", stdin=BRAIN_SEARCH_RLS_SCRIPT)
    lines = proc.stdout.strip().splitlines()
    if proc.returncode != 0 or not lines:
        tail = (proc.stderr.strip().splitlines() or ["no output"])[-1]
        raise RuntimeError(f"container script failed (exit {proc.returncode}): {tail}"[:300])
    if lines[-1] != "count=0":
        raise RuntimeError(f"brain_search without settings saw rows ({lines[-1]})")
    return "brain_search with no settings sees 0 chunks"


def demo_ids() -> set[str]:
    """Every file id in the demo manifest (folders excluded: they are not search results)."""
    found: set[str] = set()

    def walk(node: object) -> None:
        if isinstance(node, dict):
            value = node.get("id")
            if isinstance(value, str) and not value.startswith("fld_"):
                found.add(value)
            for child in node.values():
                walk(child)
        elif isinstance(node, list):
            for child in node:
                walk(child)

    walk(json.loads(DEMO_MANIFEST.read_text()).get("items", []))
    return found


def search_as(who: str, query: str) -> tuple[str, list[str]]:
    """Run `brain.cli search-as`; return the raw output and demo ids in order of appearance."""
    out = exec_in_brain("python", "-m", "brain.cli", "search-as", who, query)
    ids = demo_ids()
    seen: list[str] = []
    for token in re.findall(r"[A-Za-z0-9_\-]+", out):
        if token in ids and token not in seen:
            seen.append(token)
    return out, seen


def retry_search(name: str, who: str, query: str, ok: Callable[[list[str]], bool]) -> str:
    """Retry until ok(ids) holds (indexing and reclassify may still be running), up to 60 s."""
    deadline = time.monotonic() + SEARCH_TIMEOUT_S
    while True:
        try:
            _, ids = search_as(who, query)
            if ok(ids):
                return f"{who}: {', '.join(ids) or 'no demo documents'}"
            problem = f"unexpected results {ids}"
        except RuntimeError as exc:
            problem = str(exc)
        if time.monotonic() >= deadline:
            raise RuntimeError(f"{name}: {problem} (after {SEARCH_TIMEOUT_S}s)")
        time.sleep(3)


def need_demo(env: dict[str, str]) -> None:
    mode = env.get("GOOGLE_DRIVE_MODE", "") or "fake"
    if mode != "fake":
        raise Skip(f"GOOGLE_DRIVE_MODE={mode}")


def check_search_as_alice(env: dict[str, str]) -> str:
    need_demo(env)
    return retry_search(
        "alice",
        "alice@demo.test",
        ROBOT_QUERY,
        lambda ids: bool(ids) and ids[0] == "doc_robot_arm",
    )


def check_search_as_eve(env: dict[str, str]) -> str:
    need_demo(env)
    # Wait until the corpus is searchable at all (alice finds it), else "absent" is vacuous.
    retry_search("eve warm-up", "alice@demo.test", ROBOT_QUERY, lambda ids: "doc_robot_arm" in ids)
    return retry_search(
        "eve", "eve@outside.test", ROBOT_QUERY, lambda ids: "doc_robot_arm" not in ids
    )


def check_search_as_anonymous(env: dict[str, str]) -> str:
    need_demo(env)
    retry_search(
        "anonymous warm-up", "alice@demo.test", ROBOT_QUERY, lambda i: "doc_robot_arm" in i
    )
    return retry_search(
        "anonymous",
        "anonymous",
        "press kit",
        lambda ids: ids == ["pdf_press_kit"],
    )


def login(env: dict[str, str]) -> str:
    r = httpx.post(
        f"{API}/auth/login",
        json={
            "email": env["BOOTSTRAP_ADMIN_EMAIL"],
            "password": env["BOOTSTRAP_ADMIN_PASSWORD"],
        },
        timeout=20,
    )
    r.raise_for_status()
    token = r.json().get("access_token")
    if not isinstance(token, str) or not token:
        raise RuntimeError("no access token in login response")
    return token


SECRET_SCRIPT = """
import asyncio, sys
from cb_common.db import create_engine, create_session_factory
from control_plane.secrets_service import get_secret_value
from control_plane.security import SecretsCipher
from control_plane.settings import load_control_plane_settings

async def main() -> str:
    cfg = load_control_plane_settings()
    cipher = SecretsCipher(cfg.secrets_encryption_key.get_secret_value())
    engine = create_engine(cfg.database_url)
    try:
        async with create_session_factory(engine)() as session:
            got = await get_secret_value(session, cipher, NAME)
    finally:
        await engine.dispose()
    return "match" if got == EXPECTED else "mismatch"

print(asyncio.run(main()))
"""

# Queue checks use the dedicated smoke_checks queue set (definitions.json): ingestion_jobs has a
# real consumer (the brain worker) that would take the test messages.
QUEUE_SCRIPT = """
import asyncio, os
from cb_common.queue import MessageEnvelope, QueueClient

async def main() -> str:
    got = asyncio.Event()
    seen = []

    async def handler(env: MessageEnvelope) -> None:
        if env.type == TYPE:
            seen.append(env.payload.get("nonce"))
            got.set()

    client = QueueClient(os.environ["RABBITMQ_URL"])
    await client.connect()
    try:
        tag = await client.consume("smoke_checks", handler)
        await client.publish("smoke_checks", MessageEnvelope.new(TYPE, {"nonce": NONCE}))
        try:
            await asyncio.wait_for(got.wait(), timeout=15)
        except TimeoutError:
            return "timeout"
        return "ok" if seen == [NONCE] else "wrong-payload"
    finally:
        await client.close()

print(asyncio.run(main()))
"""

DLQ_SCRIPT = """
import asyncio, json, os, time
import aio_pika
from cb_common.queue import MessageEnvelope, QueueClient

async def find_in_dlq(url: str, deadline: float) -> bool:
    conn = await aio_pika.connect_robust(url)
    try:
        channel = await conn.channel()
        dlq = await channel.declare_queue("smoke_checks.dlq", passive=True)
        while time.monotonic() < deadline:
            msg = await dlq.get(no_ack=False, fail=False)
            if msg is None:
                await asyncio.sleep(1)
                continue
            try:
                found = json.loads(msg.body).get("type") == TYPE
            except ValueError:
                found = False
            if found:
                await msg.ack()  # remove our own message
                return True
            await msg.nack(requeue=True)
            await asyncio.sleep(1)
        return False
    finally:
        await conn.close()

async def main() -> str:
    url = os.environ["RABBITMQ_URL"]

    async def always_fail(env: MessageEnvelope) -> None:
        raise RuntimeError("smoke: forced failure")

    client = QueueClient(url, max_retries=3)
    await client.connect()
    try:
        await client.consume("smoke_checks", always_fail)
        await client.publish("smoke_checks", MessageEnvelope.new(TYPE, {}))
        # Retries wait 1s + 3s + 9s before dead-lettering.
        ok = await find_in_dlq(url, time.monotonic() + 35)
    finally:
        await client.close()
    return "ok" if ok else "not-in-dlq"

print(asyncio.run(main()))
"""


def check_secret_roundtrip(token: str) -> str:
    value = "smoke-" + secrets.token_urlsafe(24)
    headers = {"Authorization": f"Bearer {token}"}
    url = f"{API}/admin/secrets/{SECRET_NAME}"
    bodies: list[str] = []
    try:
        put = httpx.put(url, json={"value": value}, headers=headers, timeout=20)
        bodies.append(put.text)
        put.raise_for_status()
        listing = httpx.get(f"{API}/admin/secrets", headers=headers, timeout=20)
        bodies.append(listing.text)
        listing.raise_for_status()
        if any(value in b for b in bodies):
            raise RuntimeError("API response leaked the secret value")
        script = f"NAME = {SECRET_NAME!r}\nEXPECTED = {value!r}\n{SECRET_SCRIPT}"
        outcome = exec_in_control_plane(script)
        if outcome != "match":
            raise RuntimeError(f"decrypted value {outcome}")
    finally:
        with contextlib.suppress(httpx.HTTPError):
            httpx.delete(url, headers=headers, timeout=20)
    return "encrypted at rest, decrypt matches, not exposed via API"


def check_queue_consume() -> str:
    nonce = secrets.token_hex(8)
    script = f"TYPE = 'smoke.consume'\nNONCE = {nonce!r}\n{QUEUE_SCRIPT}"
    outcome = exec_in_control_plane(script, timeout=60)
    if outcome != "ok":
        raise RuntimeError(f"consume result: {outcome}")
    return ""


def check_dlq() -> str:
    script = f"TYPE = 'smoke.dlq.{secrets.token_hex(6)}'\n{DLQ_SCRIPT}"
    outcome = exec_in_control_plane(script, timeout=90)
    if outcome != "ok":
        raise RuntimeError(f"dlq result: {outcome}")
    return "dead-lettered after retries, then removed"


def mc(*args: str) -> str:
    proc = compose(
        "run", "--rm", "--no-deps", "--entrypoint", "/usr/bin/mc", "minio-init", *args, timeout=120
    )
    if proc.returncode != 0:
        tail = (proc.stderr.strip().splitlines() or ["no output"])[-1]
        raise RuntimeError(f"mc {args[0]} failed: {tail}"[:300])
    return proc.stdout


def check_minio_bucket(env: dict[str, str]) -> str:
    target = f"company/{env['MINIO_BUCKET']}"
    mc("ls", target)
    policy = mc("anonymous", "get", target).strip().lower()
    if "private" not in policy:
        raise RuntimeError("bucket is not private")
    return "exists, private"


def check_llm(token: str, env: dict[str, str]) -> str:
    if os.environ.get("SMOKE_SKIP_LLM") == "1":
        raise Skip("SMOKE_SKIP_LLM=1")
    if not any(env.get(k) for k in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY")):
        raise RuntimeError(
            "no provider key in .env; set one (and DEFAULT_CHAT_MODEL) or run with SMOKE_SKIP_LLM=1"
        )
    r = httpx.post(
        f"{API}/admin/llm/test", headers={"Authorization": f"Bearer {token}"}, timeout=90
    )
    r.raise_for_status()
    cost = r.json().get("cost_usd")
    if isinstance(cost, bool) or not isinstance(cost, int | float):
        raise RuntimeError("cost_usd is not numeric")
    return f"cost_usd={cost}"


# --- Phase 4: chat round trip (fake Telegram) -----------------------------------------------------

SENTINEL = "ZQX-RESTRICTED-7731"


def robot_arm_title() -> str:
    def find(node: object) -> str | None:
        if isinstance(node, dict):
            if node.get("id") == "doc_robot_arm" and isinstance(node.get("name"), str):
                return str(node["name"])
            for child in node.values():
                if (hit := find(child)) is not None:
                    return hit
        elif isinstance(node, list):
            for child in node:
                if (hit := find(child)) is not None:
                    return hit
        return None

    return find(json.loads(DEMO_MANIFEST.read_text())) or "Robot arm"


def need_fake_chat(env: dict[str, str]) -> None:
    mode = env.get("TELEGRAM_MODE", "") or "fake"
    if mode != "fake":
        raise Skip(f"TELEGRAM_MODE={mode}")
    need_demo(env)


def chat_say_full(sender: str, text: str, replies: list[str]) -> dict[str, object]:
    """Send one message through the fake Telegram CLI; return the parsed JSON (also recorded)."""
    proc = compose(
        "exec", "-T", "channel-gateway", "python", "-m", "channel_gateway.cli",
        "say", "--from", sender, "--json", text,
        timeout=60,
    )  # fmt: skip
    if proc.returncode != 0:
        tail = (proc.stderr.strip().splitlines() or ["no output"])[-1]
        raise RuntimeError(f"chat cli failed (exit {proc.returncode}): {tail}"[:300])
    out = proc.stdout.strip()
    data: dict[str, object] = {"text": out}
    with contextlib.suppress(ValueError):
        parsed = json.loads(out[out.find("{") :]) if "{" in out else None
        if isinstance(parsed, dict):
            data = parsed
    reply = str(data.get("text") or data.get("reply") or out)
    data["text"] = reply
    replies.append(out)  # sentinel check covers the raw output too
    replies.append(reply)
    return data


def chat_say(sender: str, text: str, replies: list[str]) -> str:
    """Send one message through the fake Telegram CLI; return the reply text (also recorded)."""
    return str(chat_say_full(sender, text, replies)["text"])


def alice_link_code(env: dict[str, str]) -> str:
    password = env.get("DEMO_PERSONA_PASSWORD", "")
    if not password:
        raise RuntimeError("DEMO_PERSONA_PASSWORD missing in .env")
    r = httpx.post(
        f"{API}/auth/login", json={"email": "alice@demo.test", "password": password}, timeout=20
    )
    r.raise_for_status()
    token = r.json().get("access_token")
    r = httpx.post(
        f"{API}/me/link-codes",
        json={"channel": "telegram"},
        headers={"Authorization": f"Bearer {token}"},
        timeout=20,
    )
    r.raise_for_status()
    code = r.json().get("code")
    if not isinstance(code, str) or not code:
        raise RuntimeError("no link code in the response")
    return code


def mentions_robot_arm(reply: str, title: str) -> bool:
    """True if the reply's Sources list cites the robot arm doc (not just the words)."""
    _, _, sources = reply.partition("Sources:")
    low = sources.lower()
    return title.lower() in low or "doc_robot_arm" in low


def run_chat_checks(env: dict[str, str]) -> None:
    """Checks 'chat: ...' share one fake Telegram user and always /unlink at the end."""
    sender = str(secrets.randbelow(9_000_000_000) + 1_000_000_000)
    title = robot_arm_title()
    replies: list[str] = []
    state: dict[str, str] = {}

    def unlinked() -> str:
        need_fake_chat(env)
        reply = chat_say(sender, ROBOT_QUERY, replies)
        if title.lower() in reply.lower() or "doc_robot_arm" in reply.lower():
            raise RuntimeError("unlinked user got the robot arm document")
        return "no robot arm source"

    def link() -> str:
        need_fake_chat(env)
        reply = chat_say(sender, f"/link {alice_link_code(env)}", replies)
        if not reply.startswith("Linked to "):
            raise RuntimeError("link reply did not start with 'Linked to '")
        state["linked"] = "1"
        return "linked as alice"

    def linked_ask() -> str:
        need_fake_chat(env)
        if "linked" not in state:
            raise RuntimeError("not linked (previous check failed)")
        deadline = time.monotonic() + SEARCH_TIMEOUT_S
        while True:
            reply = chat_say(sender, ROBOT_QUERY, replies)
            if mentions_robot_arm(reply, title):
                return "reply cites the robot arm doc"
            if time.monotonic() >= deadline:
                raise RuntimeError("linked reply never mentioned the robot arm doc")
            time.sleep(3)

    def unlink() -> str:
        need_fake_chat(env)
        if "linked" not in state:
            return "nothing to unlink"
        chat_say(sender, "/unlink", replies)
        return "unlinked"

    def no_sentinel() -> str:
        need_fake_chat(env)
        if any(SENTINEL in r for r in replies):
            raise RuntimeError("restricted sentinel leaked into a chat reply")
        return f"{len(replies) // 2} replies clean"

    check("chat: unlinked user gets no robot arm source", unlinked)
    check("chat: /link with alice's code", link)
    check("chat: linked user is answered from the robot arm doc", linked_ask)
    check("chat: /unlink", unlink)
    check("chat: restricted sentinel absent from every reply", no_sentinel)


# --- Phase 5: tools with approval (fake Telegram, Composio and planner) --------------------------

# Fixed reply texts, copied from services/agent/src/agent/ports.py (this script imports no service
# code). Keep them in step with that file.
TOOLS_NOT_ALLOWED_TEXT = "Actions are only available to linked, active accounts."
ACTION_UNAVAILABLE_TEXT = "This request is no longer available."
ACTION_REJECTED_TEXT = "Cancelled. Nothing was done."
WRITE_SLUG = "GITHUB_CREATE_AN_ISSUE"
FAKE_COMPOSIO_LOG = "/var/lib/agent/fake-composio.jsonl"


def need_fake_tools(env: dict[str, str]) -> None:
    need_fake_chat(env)
    for key in ("COMPOSIO_MODE", "AGENT_LLM_BACKEND"):
        value = env.get(key, "") or "fake"
        if value != "fake":
            raise Skip(f"{key}={value}")


def fake_write_count() -> int:
    """Number of write lines in the agent's fake Composio log (a missing log counts as 0)."""
    proc = compose("exec", "-T", "agent", "cat", FAKE_COMPOSIO_LOG, timeout=60)
    if proc.returncode != 0:
        return 0
    return sum(1 for line in proc.stdout.splitlines() if WRITE_SLUG in line)


def button_labels(data: dict[str, object]) -> list[str]:
    labels: list[str] = []
    rows = data.get("buttons")
    for row in rows if isinstance(rows, list) else []:
        for button in row if isinstance(row, list) else []:
            if isinstance(button, dict) and isinstance(button.get("text"), str):
                labels.append(button["text"])
    return labels


def button_data(data: dict[str, object], label: str) -> str:
    rows = data.get("buttons")
    for row in rows if isinstance(rows, list) else []:
        for button in row if isinstance(row, list) else []:
            if isinstance(button, dict) and button.get("text") == label:
                value = button.get("callback_data")
                if isinstance(value, str) and value:
                    return value
    raise RuntimeError(f"no {label} button with callback data")


def chat_press(sender: str, replies: list[str], *flags: str) -> dict[str, object]:
    """Press a button through the fake Telegram CLI; return {"edit": ..., "reply": ...}."""
    proc = compose(
        "exec", "-T", "channel-gateway", "python", "-m", "channel_gateway.cli",
        "press", "--from", sender, *flags, "--json",
        timeout=90,
    )  # fmt: skip
    if proc.returncode != 0:
        tail = (proc.stderr.strip().splitlines() or ["no output"])[-1]
        raise RuntimeError(f"press cli failed (exit {proc.returncode}): {tail}"[:300])
    out = proc.stdout.strip()
    try:
        data = json.loads(out[out.find("{") :])
    except ValueError as exc:
        raise RuntimeError("press output is not JSON") from exc
    if not isinstance(data, dict):
        raise RuntimeError("press output is not a JSON object")
    replies.append(out)
    return data


def org_github(token: str, connect: bool) -> None:
    """Connect or remove the shared org GitHub account (Phase 7: GitHub is org-level, so users
    never /connect it). Removing one that is not connected is fine."""
    method = "POST" if connect else "DELETE"
    r = httpx.request(
        method, f"{API}/admin/org-connections/github", headers=auth_headers(token), timeout=60
    )
    if connect or r.status_code != 404:
        r.raise_for_status()


def run_tools_checks(env: dict[str, str], token: str | None) -> None:
    """Checks 'tools: ...' share one fresh fake Telegram user and always /unlink at the end.
    GitHub is org-level: the admin connects the shared account, and it is removed again."""
    sender = str(secrets.randbelow(9_000_000_000) + 1_000_000_000)
    replies: list[str] = []
    state: dict[str, object] = {}
    read_cmd = '/tool GITHUB_LIST_REPOSITORY_ISSUES {"owner":"acme","repo":"demo"}'

    def write_cmd(title: str) -> str:
        args = {"owner": "acme", "repo": "demo", "title": title, "body": "smoke test"}
        return f"/tool {WRITE_SLUG} {json.dumps(args)}"

    def need_linked() -> None:
        need_fake_tools(env)
        if "linked" not in state:
            raise RuntimeError("not linked (previous check failed)")

    def unlinked() -> str:
        need_fake_tools(env)
        reply = chat_say(sender, "/tool GITHUB_LIST_PULL_REQUESTS {}", replies)
        if reply != TOOLS_NOT_ALLOWED_TEXT:
            raise RuntimeError("unlinked user did not get the not-allowed text")
        return "tools refused for unlinked user"

    def link() -> str:
        need_fake_tools(env)
        reply = chat_say(sender, f"/link {alice_link_code(env)}", replies)
        if not reply.startswith("Linked to "):
            raise RuntimeError("link reply did not start with 'Linked to '")
        state["linked"] = "1"
        return "linked as alice"

    def need_admin() -> str:
        if not token:
            raise RuntimeError("no admin token (login failed)")
        return token

    def not_connected() -> str:
        need_linked()
        org_github(need_admin(), connect=False)
        reply = chat_say(sender, read_cmd, replies)
        if "admin" not in reply.lower() or "connect" not in reply.lower():
            raise RuntimeError("expected the 'ask an admin to connect it' reply")
        if "connect" not in chat_say(sender, "/connect github", replies).lower():
            raise RuntimeError("/connect github should explain the shared account")
        return "asks for the admin to connect the shared account"

    def connect_then_read() -> str:
        need_linked()
        org_github(need_admin(), connect=True)
        state["org_connected"] = "1"
        reply = chat_say(sender, read_cmd, replies)
        if not re.search(r"#\d+", reply):
            raise RuntimeError("read did not list issues")
        return "read lists issues"

    def propose() -> str:
        need_linked()
        state["count0"] = fake_write_count()
        title = f"smoke-{secrets.token_hex(4)}"
        data = chat_say_full(sender, write_cmd(title), replies)
        labels = button_labels(data)
        if "Approve" not in labels or "Reject" not in labels:
            raise RuntimeError(f"expected Approve and Reject buttons, got {labels}")
        if title not in str(data["text"]):
            raise RuntimeError("proposal does not show the issue title")
        state["approve_data"] = button_data(data, "Approve")
        if fake_write_count() != state["count0"]:
            raise RuntimeError("write ran before approval")
        return "approval buttons shown, nothing executed"

    def approve() -> str:
        need_linked()
        if "approve_data" not in state:
            raise RuntimeError("no proposal (previous check failed)")
        result = chat_press(sender, replies, "--approve")
        if "Approved" not in str(result.get("edit") or ""):
            raise RuntimeError("preview was not edited to Approved")
        if not result.get("reply"):
            raise RuntimeError("no result reply after approval")
        before = state["count0"]
        if not isinstance(before, int) or fake_write_count() != before + 1:
            raise RuntimeError("expected exactly one write in the fake log")
        return "executed once"

    def press_again() -> str:
        need_linked()
        if "approve_data" not in state:
            raise RuntimeError("no proposal (previous check failed)")
        before = fake_write_count()
        result = chat_press(sender, replies, "--data", str(state["approve_data"]))
        if str(result.get("edit") or "") != ACTION_UNAVAILABLE_TEXT:
            raise RuntimeError("second press was not answered with the unavailable text")
        if fake_write_count() != before:
            raise RuntimeError("second press wrote again")
        return "second press is a no-op"

    def reject() -> str:
        need_linked()
        before = fake_write_count()
        chat_say_full(sender, write_cmd(f"smoke-{secrets.token_hex(4)}"), replies)
        result = chat_press(sender, replies, "--reject")
        if str(result.get("edit") or "") != ACTION_REJECTED_TEXT:
            raise RuntimeError("reject did not edit to the rejected text")
        if fake_write_count() != before:
            raise RuntimeError("rejected write ran")
        return "rejected, nothing written"

    def unlink() -> str:
        need_fake_tools(env)
        if "org_connected" in state and token:
            with contextlib.suppress(httpx.HTTPError):
                org_github(token, connect=False)
        if "linked" not in state:
            return "nothing to unlink"
        chat_say(sender, "/unlink", replies)
        return "unlinked"

    check("tools: unlinked user is refused", unlinked)
    check("tools: /link with alice's code", link)
    check("tools: GitHub before the admin connects it asks for the admin", not_connected)
    check("tools: admin connects the shared GitHub, then the read lists issues", connect_then_read)
    check("tools: write shows Approve/Reject and does not run yet", propose)
    check("tools: Approve runs the write exactly once", approve)
    check("tools: pressing the same button again does nothing", press_again)
    check("tools: Reject cancels and nothing is written", reject)
    check("tools: /unlink (and remove the shared GitHub again)", unlink)


# --- Phase 6: dashboard, config propagation, policies, usage, traces -----------------------------

CLIENT_HEADER = {"X-CB-Client": "dashboard"}
CONFIG_WAIT_S = 60
DASHBOARD_SECRET_KEY = "composio.api_key"  # hot-reloaded by the agent only; harmless in fake mode


def auth_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def admin_get(token: str, path: str, **params: object) -> Any:
    r = httpx.get(f"{API}{path}", headers=auth_headers(token), params=params or None, timeout=30)
    r.raise_for_status()
    return r.json()


def check_dashboard_serves() -> str:
    page = httpx.get(f"{DASHBOARD}/", timeout=10)
    page.raise_for_status()
    if '<div id="root">' not in page.text:
        raise RuntimeError("/ did not return the dashboard shell")
    csp = page.headers.get("content-security-policy", "")
    if "frame-ancestors 'none'" not in csp:
        raise RuntimeError("CSP header missing")
    spa = httpx.get(f"{DASHBOARD}/users", timeout=10)
    if spa.status_code != 200 or '<div id="root">' not in spa.text:
        raise RuntimeError(f"SPA fallback failed (HTTP {spa.status_code})")
    api = httpx.get(f"{DASHBOARD}/api/healthz", timeout=10)
    api.raise_for_status()
    internal = httpx.get(f"{DASHBOARD}/api/internal/v1/config/agent", timeout=10)
    if internal.status_code != 404:
        raise RuntimeError(
            f"/api/internal reachable through the proxy (HTTP {internal.status_code})"
        )
    return "SPA, /api proxy and security headers ok; /api/internal blocked"


def _refresh_cookie(resp: httpx.Response) -> str:
    """The raw Set-Cookie line for cb_refresh (never printed)."""
    for line in resp.headers.get_list("set-cookie"):
        if line.startswith("cb_refresh="):
            return line
    raise RuntimeError("no cb_refresh cookie in the response")


def _cookie_value(line: str) -> str:
    return line.split(";", 1)[0].split("=", 1)[1]


def check_session_login(env: dict[str, str]) -> str:
    url = f"{DASHBOARD}/api/auth/session"
    body = {"email": env["BOOTSTRAP_ADMIN_EMAIL"], "password": env["BOOTSTRAP_ADMIN_PASSWORD"]}
    no_header = httpx.post(f"{url}/login", json=body, timeout=20)
    if no_header.status_code != 403:
        raise RuntimeError(f"login without X-CB-Client gave HTTP {no_header.status_code}, not 403")
    login_resp = httpx.post(f"{url}/login", json=body, headers=CLIENT_HEADER, timeout=20)
    login_resp.raise_for_status()
    data = login_resp.json()
    if not data.get("access_token") or "admin" not in data.get("user", {}).get("roles", []):
        raise RuntimeError("session login did not return an admin session")
    line = _refresh_cookie(login_resp).lower()
    for attr in ("httponly", "samesite=strict", "path=/api/auth/session"):
        if attr not in line:
            raise RuntimeError(f"cookie attribute missing: {attr}")
    cookie = {**CLIENT_HEADER, "Cookie": f"cb_refresh={_cookie_value(_refresh_cookie(login_resp))}"}
    refreshed = httpx.post(f"{url}/refresh", headers=cookie, timeout=20)
    refreshed.raise_for_status()
    if not refreshed.json().get("access_token"):
        raise RuntimeError("refresh returned no access token")
    fresh = {**CLIENT_HEADER, "Cookie": f"cb_refresh={_cookie_value(_refresh_cookie(refreshed))}"}
    out = httpx.post(f"{url}/logout", headers=fresh, timeout=20)
    if out.status_code != 204:
        raise RuntimeError(f"logout gave HTTP {out.status_code}")
    return "login, rotation and logout via the cookie; CSRF header enforced"


def check_signup_approve(token: str, env: dict[str, str]) -> str:
    domain = env.get("SIGNUP_ALLOWED_DOMAINS", "").split(",")[0].strip() or env.get(
        "GOOGLE_WORKSPACE_DOMAIN", ""
    )
    if not domain:
        raise Skip("no signup domain (SIGNUP_ALLOWED_DOMAINS / GOOGLE_WORKSPACE_DOMAIN empty)")
    email = f"smoke-{secrets.token_hex(4)}@{domain}"
    password = secrets.token_urlsafe(24)
    r = httpx.post(f"{API}/auth/signup", json={"email": email, "password": password}, timeout=20)
    if r.status_code in (403, 429):
        raise Skip(f"signup unavailable (HTTP {r.status_code})")
    if r.status_code != 202:
        raise RuntimeError(f"signup gave HTTP {r.status_code}, expected 202")
    user_id = ""
    try:
        page = admin_get(token, "/admin/users", q=email)
        match = [u for u in page["items"] if u["email"].lower() == email.lower()]
        if not match or match[0]["status"] != "pending":
            raise RuntimeError("signed-up user is not listed as pending")
        user_id = match[0]["id"]
        ok = httpx.post(
            f"{API}/admin/users/{user_id}/approve", headers=auth_headers(token), timeout=20
        )
        ok.raise_for_status()
        if admin_get(token, f"/admin/users/{user_id}")["status"] != "active":
            raise RuntimeError("approved user is not active")
    finally:
        if user_id:  # there is no delete: leave the throwaway account disabled
            with contextlib.suppress(httpx.HTTPError):
                httpx.post(
                    f"{API}/admin/users/{user_id}/disable", headers=auth_headers(token), timeout=20
                )
    return "pending, approved, then disabled again"


# --- Phase 7: user portal ------------------------------------------------------------------

PORTAL_DOC = "slides_q3_roadmap"  # "Q3 roadmap", an Engineering doc at level internal


def demo_drive(*args: str) -> None:
    """Mutate the fake Drive the way ``make demo-drive`` does (the script runs in the worker)."""
    script = (ROOT / "scripts" / "demo_drive.py").read_text()
    proc = compose("exec", "-T", "brain-worker", "python", "-", *args, stdin=script, timeout=60)
    if proc.returncode != 0:
        tail = (proc.stderr.strip().splitlines() or ["no output"])[-1]
        raise RuntimeError(f"demo-drive failed (exit {proc.returncode}): {tail}"[:300])


def run_user_portal_checks(token: str, env: dict[str, str]) -> None:
    """Phase 7 in fake modes: sign up -> approve -> log in -> onboarding (link via code, connect
    Drive, Gmail and Calendar) -> ask the bot -> the answer cites the user's Drive file -> the
    message shows in the user's own usage and traces, and another user cannot open the trace.
    Everything it changes is put back (the throwaway account stays disabled)."""

    def flow() -> str:
        need_fake_tools(env)
        domain = env.get("SIGNUP_ALLOWED_DOMAINS", "").split(",")[0].strip() or env.get(
            "GOOGLE_WORKSPACE_DOMAIN", ""
        )
        if not domain:
            raise Skip("no signup domain")
        admin = auth_headers(token)
        email = f"portal-{secrets.token_hex(4)}@{domain}"
        password = secrets.token_urlsafe(24)
        sender = str(secrets.randbelow(9_000_000_000) + 1_000_000_000)
        replies: list[str] = []
        user_id = ""
        shared = linked = False
        try:
            r = httpx.post(
                f"{API}/auth/signup", json={"email": email, "password": password}, timeout=20
            )
            if r.status_code in (403, 429):
                raise Skip(f"signup unavailable (HTTP {r.status_code})")
            r.raise_for_status()
            user_id = next(
                u["id"]
                for u in admin_get(token, "/admin/users", q=email)["items"]
                if u["email"] == email
            )
            for path, body in (
                (f"/admin/users/{user_id}/approve", None),
                (f"/admin/users/{user_id}/roles", {"roles": ["member"]}),
                (f"/admin/users/{user_id}/departments", {"departments": ["Engineering"]}),
            ):
                method = "POST" if body is None else "PUT"
                httpx.request(
                    method, f"{API}{path}", json=body, headers=admin, timeout=20
                ).raise_for_status()
            login_resp = httpx.post(
                f"{API}/auth/login", json={"email": email, "password": password}, timeout=20
            )
            login_resp.raise_for_status()
            me = auth_headers(login_resp.json()["access_token"])
            if (
                httpx.get(f"{API}/me", headers=me, timeout=20).json().get("onboarded_at")
                is not None
            ):
                raise RuntimeError("a newly approved user should start onboarding")
            for path in ("/admin/users", "/admin/traces", "/admin/providers"):
                if httpx.get(f"{API}{path}", headers=me, timeout=20).status_code != 403:
                    raise RuntimeError(f"a member reached {path}")

            # Onboarding step 1: link Telegram with a code (the t.me deep link sends /start CODE).
            code = httpx.post(
                f"{API}/me/link-codes", json={"channel": "telegram"}, headers=me, timeout=20
            )
            code.raise_for_status()
            reply = chat_say(sender, f"/start {code.json()['code']}", replies)
            if not reply.startswith("Linked to"):
                raise RuntimeError(f"link via /start failed: {reply[:80]}")
            linked = True

            # Step 2: the user's own Drive (a demo file shared with them by name), Gmail, Calendar.
            demo_drive("share", PORTAL_DOC, "user", email)
            shared = True
            for provider in ("google_drive", "gmail", "googlecalendar"):
                started = httpx.post(
                    f"{API}/me/connections/{provider}/connect",
                    params={"return_to": "welcome"},
                    headers=me,
                    timeout=60,
                )
                if started.status_code == 409:
                    raise Skip(f"{provider}: {started.json().get('detail')}")
                started.raise_for_status()
            conns = {
                c["provider"]: c["status"]
                for c in httpx.get(f"{API}/me/connections", headers=me, timeout=30).json()
            }
            if any(
                conns.get(p) != "connected" for p in ("google_drive", "gmail", "googlecalendar")
            ):
                raise RuntimeError(f"not all connected: {conns}")
            httpx.post(f"{API}/me/onboarding/complete", headers=me, timeout=20).raise_for_status()

            # Ask until the user's Drive file has been indexed and is cited.
            deadline = time.monotonic() + 120
            while True:
                reply = chat_say(sender, "What is on the Q3 roadmap?", replies)
                if "q3 roadmap" in reply.partition("Sources:")[2].lower():
                    break
                if time.monotonic() > deadline:
                    raise RuntimeError(f"answer never cited the Q3 roadmap: {reply[:120]}")
                time.sleep(5)

            today = datetime.now(UTC).date().isoformat()
            days = httpx.get(f"{API}/me/usage/daily", headers=me, timeout=30).json()
            todays = next((d for d in days if d["day"] == today), None)
            if not todays or todays["messages"] < 1:
                raise RuntimeError(f"/me/usage/daily has no message today: {todays}")
            traces = httpx.get(f"{API}/me/traces", headers=me, timeout=30).json()["items"]
            if not traces:
                raise RuntimeError("/me/traces is empty")
            other = alice_token(env)
            peek = httpx.get(f"{API}/me/traces/{traces[0]['trace_id']}", headers=other, timeout=20)
            if peek.status_code != 404:
                raise RuntimeError(f"another user opened the trace (HTTP {peek.status_code})")
            return (
                f"onboarded, linked, 3 providers connected, cited Q3 roadmap; "
                f"{todays['messages']} message(s) today, {len(traces)} trace(s), others get 404"
            )
        finally:
            with contextlib.suppress(Exception):
                if linked:
                    chat_say(sender, "/unlink", replies)
            with contextlib.suppress(Exception):
                if shared:
                    demo_drive("unshare", PORTAL_DOC, "user", email)
            if user_id:
                with contextlib.suppress(httpx.HTTPError):
                    httpx.post(f"{API}/admin/users/{user_id}/disable", headers=admin, timeout=20)

    check("portal: signup to onboarding to cited answer, own usage and traces", flow)


def alice_token(env: dict[str, str]) -> dict[str, str]:
    r = httpx.post(
        f"{API}/auth/login",
        json={"email": "alice@demo.test", "password": env.get("DEMO_PERSONA_PASSWORD", "")},
        timeout=20,
    )
    r.raise_for_status()
    return auth_headers(r.json()["access_token"])


def settings_revision(token: str) -> int:
    return int(admin_get(token, "/admin/settings")["revision"])


def wait_service_applied(token: str, service: str, revision: int) -> str:
    deadline = time.monotonic() + CONFIG_WAIT_S
    while True:
        rows = admin_get(token, "/admin/services")
        row = next((r for r in rows if r["service"] == service), None)
        if row and row["state"] == "applied" and (row["applied_revision"] or 0) >= revision:
            return f"{service} applied revision {row['applied_revision']}"
        if time.monotonic() >= deadline:
            state = row["state"] if row else "missing"
            raise RuntimeError(
                f"{service} did not apply revision {revision} in {CONFIG_WAIT_S}s ({state})"
            )
        time.sleep(3)


def check_config_propagation(token: str, env: dict[str, str]) -> str:
    mode = env.get("TELEGRAM_MODE", "") or "fake"
    if mode != "fake":
        raise Skip(f"TELEGRAM_MODE={mode}")
    headers = auth_headers(token)
    item = next(
        i for i in admin_get(token, "/admin/settings", group="telegram")["items"]
        if i["key"] == "telegram.mode"
    )  # fmt: skip
    stored = item["value"] if item["source"] == "db" else None
    url = f"{API}/admin/settings/telegram.mode"
    try:
        httpx.put(url, json={"value": "off"}, headers=headers, timeout=20).raise_for_status()
        detail = wait_service_applied(token, "channel-gateway", settings_revision(token))
    finally:
        # Restore: the previous stored value, or no stored value (back to the env fallback).
        if stored is None:
            restore = httpx.delete(url, headers=headers, timeout=20)
        else:
            restore = httpx.put(url, json={"value": stored}, headers=headers, timeout=20)
        restore.raise_for_status()
    wait_service_applied(token, "channel-gateway", settings_revision(token))
    return f"{detail}; restored"


def check_secret_never_returned(token: str, env: dict[str, str]) -> str:
    value = "smoke-" + secrets.token_urlsafe(24)
    headers = auth_headers(token)
    url = f"{API}/admin/settings/{DASHBOARD_SECRET_KEY}"
    seen: list[str] = []
    try:
        put = httpx.put(url, json={"value": value}, headers=headers, timeout=20)
        seen.append(put.text)
        put.raise_for_status()
        for path in ("/admin/settings", "/admin/secrets", "/admin/services"):
            resp = httpx.get(f"{API}{path}", headers=headers, timeout=20)
            seen.append(resp.text)
            resp.raise_for_status()
        if any(value in text for text in seen):
            raise RuntimeError("an admin response leaked the secret value")
        view = next(
            i
            for i in admin_get(token, "/admin/settings")["items"]
            if i["key"] == DASHBOARD_SECRET_KEY
        )
        if not view["is_set"] or view["value"] is not None:
            raise RuntimeError("secret view should be set with a null value")
        # The vault entry is managed through /admin/settings only.
        direct = httpx.put(
            f"{API}/admin/secrets/config.{DASHBOARD_SECRET_KEY}",
            json={"value": value},
            headers=headers,
            timeout=20,
        )
        if direct.status_code != 409:
            raise RuntimeError(f"direct vault write gave HTTP {direct.status_code}, expected 409")
    finally:
        with contextlib.suppress(httpx.HTTPError):
            httpx.delete(url, headers=headers, timeout=20)
    return "stored in the vault, masked in every admin response"


def check_usage(token: str) -> str:
    today = datetime.now(UTC).date()
    rows = admin_get(
        token,
        "/admin/usage/daily",
        start=(today - timedelta(days=7)).isoformat(),
        end=today.isoformat(),
        group_by="service",
    )
    if not isinstance(rows, list):
        raise RuntimeError("usage/daily did not return a list")
    return f"{len(rows)} rows"


def run_dashboard_chat_checks(token: str, env: dict[str, str]) -> None:
    """Tool-policy and trace checks share one fresh fake Telegram user and always clean up."""
    sender = str(secrets.randbelow(9_000_000_000) + 1_000_000_000)
    replies: list[str] = []
    state: dict[str, str] = {}
    headers = auth_headers(token)
    read_cmd = '/tool GITHUB_LIST_REPOSITORY_ISSUES {"owner":"acme","repo":"demo"}'

    def need_linked() -> None:
        need_fake_tools(env)
        if "skip" in state:
            raise Skip(state["skip"])
        if "linked" not in state:
            raise RuntimeError("not linked (previous check failed)")

    def poll_reply(command: str, accept: Callable[[str], bool], seconds: int = 30) -> str:
        deadline = time.monotonic() + seconds
        while True:
            reply = chat_say(sender, command, replies)
            if accept(reply):
                return reply
            if time.monotonic() >= deadline:
                raise RuntimeError("the reply never changed to the expected one")
            time.sleep(3)

    def link() -> str:
        need_fake_tools(env)
        roles = admin_get(token, "/admin/users", q="alice@demo.test")["items"]
        if any("admin" in u["roles"] for u in roles if u["email"] == "alice@demo.test"):
            state["skip"] = "alice is an admin in this stack"
            raise Skip(state["skip"])
        reply = chat_say(sender, f"/link {alice_link_code(env)}", replies)
        if not reply.startswith("Linked to "):
            raise RuntimeError("link reply did not start with 'Linked to '")
        state["linked"] = "1"
        org_github(token, connect=True)
        state["org_connected"] = "1"
        return "linked as alice; shared GitHub connected"

    def restricted() -> str:
        need_linked()
        poll_reply(read_cmd, lambda r: re.search(r"#\d+", r) is not None, 10)  # allowed first
        roles = admin_get(token, "/admin/roles")
        admin_id = next(r["id"] for r in roles if r["name"] == "admin")
        created = httpx.post(
            f"{API}/admin/tool-policies",
            json={"toolkit": "github", "role_id": admin_id, "access": "write"},
            headers=headers,
            timeout=20,
        )
        created.raise_for_status()
        state["policy"] = created.json()["id"]
        poll_reply(read_cmd, lambda r: r == TOOLS_NOT_ALLOWED_TEXT)
        return "alice refused once github is limited to admins"

    def restored() -> str:
        need_linked()
        if "policy" not in state:
            raise RuntimeError("no policy (previous check failed)")
        httpx.delete(
            f"{API}/admin/tool-policies/{state.pop('policy')}", headers=headers, timeout=20
        ).raise_for_status()
        poll_reply(read_cmd, lambda r: r != TOOLS_NOT_ALLOWED_TEXT)
        return "access restored after deleting the policy"

    def traced() -> str:
        need_linked()
        since = (datetime.now(UTC) - timedelta(seconds=30)).isoformat()
        chat_say(sender, ROBOT_QUERY, replies)
        deadline = time.monotonic() + 40
        while True:
            page = admin_get(token, "/admin/traces", since=since, root="agent.message", limit=20)
            for item in page["items"]:
                detail = admin_get(token, f"/admin/traces/{item['trace_id']}")
                names = {sp["span"] for sp in detail["spans"]}
                if {"agent.message", "brain.search"} <= names:
                    return f"trace with {len(detail['spans'])} spans"
            if time.monotonic() >= deadline:
                raise RuntimeError("no trace with agent.message and brain.search spans appeared")
            time.sleep(3)

    def cleanup() -> str:
        if policy := state.pop("policy", ""):
            with contextlib.suppress(httpx.HTTPError):
                httpx.delete(f"{API}/admin/tool-policies/{policy}", headers=headers, timeout=20)
        if state.pop("org_connected", ""):
            with contextlib.suppress(httpx.HTTPError):
                org_github(token, connect=False)
        if "linked" in state:
            chat_say(sender, "/unlink", replies)
            return "unlinked"
        return "nothing to unlink"

    try:
        check("dashboard: link alice for the policy and trace checks", link)
        check("dashboard: tool policy restricts github to admins", restricted)
        check("dashboard: deleting the policy restores access", restored)
        check("dashboard: a chat message produces agent.message and brain.search spans", traced)
    finally:
        check("dashboard: cleanup (policy removed, /unlink)", cleanup)


def main() -> int:
    env = load_env()
    started = time.monotonic()
    check("health: control-plane /healthz", check_healthz)
    check("health: control-plane /readyz (db, queue, gateway)", check_readyz)
    check("health: RabbitMQ alarms", lambda: check_rabbit(env))
    check("health: MinIO console reachable", check_minio_console)
    check("health: compose services healthy", check_compose_health)
    check("health: event-receiver /healthz", check_event_receiver_health)
    check("health: brain-worker /readyz", lambda: check_brain_ready("brain-worker"))
    check("health: brain-scheduler /readyz", lambda: check_brain_ready("brain-scheduler"))

    check("health: brain-api /readyz", check_brain_api_ready)
    check("health: channel-gateway", lambda: check_service_healthz("channel-gateway", 8003))
    check("health: agent", lambda: check_service_healthz("agent", 8004))
    check(
        "security: brain-api rejects unauthenticated search (401)", check_brain_api_requires_token
    )

    token_holder: list[str] = []

    def do_login() -> str:
        token_holder.append(login(env))
        return ""

    def do_me() -> str:
        if not token_holder:
            raise RuntimeError("no token (login failed)")
        r = httpx.get(
            f"{API}/me", headers={"Authorization": f"Bearer {token_holder[0]}"}, timeout=20
        )
        r.raise_for_status()
        roles = r.json().get("roles", [])
        if "admin" not in roles:
            raise RuntimeError(f"admin role missing (roles={roles})")
        return "roles include admin"

    check("auth: admin login", do_login)
    check("auth: GET /me is admin", do_me)

    def need_token(fn: Callable[[str], str]) -> Callable[[], str]:
        def run() -> str:
            if not token_holder:
                raise RuntimeError("no token (login failed)")
            return fn(token_holder[0])

        return run

    check("vault: secret round-trip", need_token(check_secret_roundtrip))
    check("queue: publish and consume", check_queue_consume)
    check("queue: failing handler reaches DLQ", check_dlq)
    check("storage: MinIO bucket exists and is private", lambda: check_minio_bucket(env))
    check("webhook: unsigned Drive notification is rejected (401)", check_unsigned_webhook)
    check(
        "security: control_plane role cannot read brain.chunks",
        check_control_plane_cannot_read_chunks,
    )
    check("ingestion: demo Drive indexed and searchable", lambda: check_demo_ingestion(env))
    check(
        "security: brain_search sees no chunks without access settings (RLS)",
        check_brain_search_rls,
    )
    check("access: alice finds doc_robot_arm first", lambda: check_search_as_alice(env))
    check("access: eve (outside) cannot find doc_robot_arm", lambda: check_search_as_eve(env))
    check("access: anonymous only gets pdf_press_kit", lambda: check_search_as_anonymous(env))
    check("llm: /admin/llm/test", need_token(lambda t: check_llm(t, env)))
    run_chat_checks(env)
    run_tools_checks(env, token_holder[0] if token_holder else None)

    check("dashboard: serves the SPA, proxies /api, blocks /api/internal", check_dashboard_serves)
    check("dashboard: cookie session login, refresh and logout", lambda: check_session_login(env))
    check(
        "dashboard: password signup, approve (pending to active)",
        need_token(lambda t: check_signup_approve(t, env)),
    )
    check(
        "config: telegram.mode change reaches channel-gateway, then is restored",
        need_token(lambda t: check_config_propagation(t, env)),
    )
    check(
        "config: a vault secret is never returned by the admin API",
        need_token(lambda t: check_secret_never_returned(t, env)),
    )
    check("usage: /admin/usage/daily answers", need_token(check_usage))
    if token_holder:
        run_dashboard_chat_checks(token_holder[0], env)
        run_user_portal_checks(token_holder[0], env)

    counts = {s: sum(1 for r in results if r[0] == s) for s in ("PASS", "FAIL", "SKIP")}
    print(
        f"\n{counts['PASS']} passed, {counts['FAIL']} failed, {counts['SKIP']} skipped "
        f"in {time.monotonic() - started:.0f}s"
    )
    return 1 if counts["FAIL"] else 0


if __name__ == "__main__":
    sys.exit(main())
