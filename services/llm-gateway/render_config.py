"""Gateway supervisor: render the LiteLLM config, run the proxy as a child, follow the CP.

LiteLLM cannot include models conditionally, so a model is only listed when the API key of
its provider is set. With no provider keys at all the gateway still starts (empty model list).
Stdlib only (this runs inside the LiteLLM image, so it must not import cb_common): the output is
JSON, which is valid YAML.

Supervisor: settings come from the control plane (GET /internal/v1/config/llm-gateway, Bearer
CONFIG_TOKEN_LLM_GATEWAY), falling back to env with no token or an unreachable control plane. The
config file only holds ``os.environ/<VAR>`` references; key values live in the child's environment.
A new revision re-renders and restarts the child; status is reported after each applied revision.
Values and keys are never printed, only key names and revisions.
"""

import hashlib
import json
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any

CONFIG_PATH = "/tmp/litellm_config.json"

# Duplicated from cb_common.config_keys (llm.* keys -> env names); keep in sync with REGISTRY.
KEY_ENV = {
    "llm.openai_api_key": "OPENAI_API_KEY",
    "llm.anthropic_api_key": "ANTHROPIC_API_KEY",
    "llm.gemini_api_key": "GEMINI_API_KEY",
    "llm.default_chat_model": "DEFAULT_CHAT_MODEL",
    "llm.fallback_chat_model": "FALLBACK_CHAT_MODEL",
    "llm.embedding_model": "EMBEDDING_MODEL",
    "llm.extraction_model": "EXTRACTION_MODEL",
}
SERVICE = "llm-gateway"
HTTP_TIMEOUT = 5.0
KILL_AFTER = 20.0
TICK = 1.0
DEFAULT_POLL_SECONDS = 30.0
LITELLM_CMD = ["litellm", "--config", CONFIG_PATH, "--host", "0.0.0.0", "--port", "4000"]

# LiteLLM "provider/model" prefix -> env var holding that provider's API key.
PROVIDER_KEYS = {
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "gemini": "GEMINI_API_KEY",
}

# alias -> env var holding the "provider/model" string
ALIASES = {
    "chat-default": "DEFAULT_CHAT_MODEL",
    "chat-fallback": "FALLBACK_CHAT_MODEL",
    "embedding": "EMBEDDING_MODEL",
    # Cheap model for entity extraction (brain). Optional: skipped when EXTRACTION_MODEL is unset.
    "extract": "EXTRACTION_MODEL",
}


def _qualify(model: str, env: dict[str, str]) -> str | None:
    """Return "provider/model". A bare model name (e.g. "gpt-4o-mini") is assigned to the only
    provider with a key set; with zero or several keys it is ambiguous and returns None."""
    if "/" in model:
        return model
    configured = [p for p, var in PROVIDER_KEYS.items() if env.get(var)]
    if len(configured) == 1:
        return f"{configured[0]}/{model}"
    return None


def build_config(env: dict[str, str]) -> dict[str, object]:
    model_list: list[dict[str, object]] = []
    for alias, var in ALIASES.items():
        raw = env.get(var, "").strip()
        if not raw:
            print(f"llm-gateway: skipping alias {alias!r} ({var} not set)", flush=True)
            continue
        model = _qualify(raw, env)
        if model is None:
            print(
                f"llm-gateway: skipping alias {alias!r}: {var}={raw!r} has no provider prefix; "
                "use the form provider/model, e.g. openai/gpt-4o-mini",
                flush=True,
            )
            continue
        key_var = PROVIDER_KEYS.get(model.split("/", 1)[0])
        if key_var is None or not env.get(key_var):
            print(
                f"llm-gateway: skipping alias {alias!r} ({model!r}: provider key not set)",
                flush=True,
            )
            continue
        model_list.append(
            {
                "model_name": alias,
                "litellm_params": {"model": model, "api_key": f"os.environ/{key_var}"},
            }
        )
    aliases = {m["model_name"] for m in model_list}
    config: dict[str, object] = {
        "model_list": model_list,
        # TODO(phase-6): provider keys come from the secrets vault, not env vars.
        "general_settings": {
            "master_key": "os.environ/LITELLM_MASTER_KEY",
            "database_url": "os.environ/DATABASE_URL",
        },
    }
    if {"chat-default", "chat-fallback"} <= aliases:
        config["router_settings"] = {"fallbacks": [{"chat-default": ["chat-fallback"]}]}
    return config


def payload_env(values: Mapping[str, Any]) -> dict[str, str]:
    """Map payload values (stored keys only) to env var names; non-empty strings only."""
    out: dict[str, str] = {}
    for key, var in KEY_ENV.items():
        val = values.get(key)
        if isinstance(val, str) and val.strip():
            out[var] = val
    return out


class Supervisor:
    def __init__(
        self,
        env: Mapping[str, str],
        *,
        popen: Callable[..., Any] = subprocess.Popen,
        urlopen: Callable[..., Any] = urllib.request.urlopen,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        config_path: str = CONFIG_PATH,
    ) -> None:
        self.base_env = dict(env)
        self.popen = popen
        self.urlopen = urlopen
        self.clock = clock
        self.sleep = sleep
        self.config_path = config_path
        self.url = self.base_env.get("CONTROL_PLANE_URL", "").rstrip("/")
        self.token = self.base_env.get("CONFIG_TOKEN_LLM_GATEWAY", "")
        try:
            self.poll_seconds = max(1.0, float(self.base_env.get("CONFIG_POLL_SECONDS", "")))
        except ValueError:
            self.poll_seconds = DEFAULT_POLL_SECONDS
        self.revision: int | None = None  # None = env only / nothing fetched yet
        self.overrides: dict[str, str] = {}
        self.child: Any = None
        self.running_fp: str | None = None
        self.stop_signal: int | None = None

    @property
    def remote(self) -> bool:
        return bool(self.url and self.token)

    # --- control plane -------------------------------------------------------------------
    def _request(self, path: str, *, data: bytes | None = None, etag: str | None = None) -> Any:
        req = urllib.request.Request(
            f"{self.url}{path}", data=data, method="POST" if data is not None else "GET"
        )
        req.add_header("Authorization", f"Bearer {self.token}")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if etag is not None:
            req.add_header("If-None-Match", etag)
        return self.urlopen(req, timeout=HTTP_TIMEOUT)

    def fetch(self) -> tuple[int, dict[str, Any]] | None:
        """New (revision, values), or None on 304 / any failure (never raises)."""
        if not self.remote:
            return None
        etag = f'"{self.revision}"' if self.revision is not None else None
        try:
            with self._request(f"/internal/v1/config/{SERVICE}", etag=etag) as resp:
                if getattr(resp, "status", 200) == 304:
                    return None
                body = json.loads(resp.read())
            revision = int(body["revision"])
            values = body.get("values") or {}
            if not isinstance(values, dict):
                raise ValueError("values")
        except urllib.error.HTTPError as exc:
            if exc.code != 304:
                print(f"llm-gateway: config fetch failed (HTTP {exc.code})", flush=True)
            return None
        except Exception as exc:
            print(f"llm-gateway: config fetch failed ({type(exc).__name__})", flush=True)
            return None
        if revision == self.revision:
            return None
        return revision, values

    def report(self, ok: bool, error_code: str | None = None) -> None:
        if not self.remote or self.revision is None:
            return
        body = json.dumps({"revision": self.revision, "ok": ok, "error_code": error_code})
        try:
            self._request(f"/internal/v1/status/{SERVICE}", data=body.encode()).close()
        except Exception as exc:
            print(f"llm-gateway: status report failed ({type(exc).__name__})", flush=True)

    # --- child ---------------------------------------------------------------------------
    def effective_env(self) -> dict[str, str]:
        return {**self.base_env, **self.overrides}

    def render(self) -> None:
        with open(self.config_path, "w") as fh:
            json.dump(build_config(self.effective_env()), fh)

    def fingerprint(self, overrides: Mapping[str, str]) -> str:
        """Hash of the effective llm.* values (payload else env); never logged."""
        env = {**self.base_env, **overrides}
        blob = json.dumps([env.get(var, "") for var in KEY_ENV.values()])
        return hashlib.sha256(blob.encode()).hexdigest()

    def start_child(self) -> None:
        self.running_fp = self.fingerprint(self.overrides)
        self.render()
        self.child = self.popen(LITELLM_CMD, env=self.effective_env())

    def stop_child(self) -> int:
        child = self.child
        if child is None:
            return 0
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=KILL_AFTER)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
        self.child = None
        return int(child.returncode or 0)

    def apply(self, revision: int, values: Mapping[str, Any]) -> None:
        """Adopt a revision and (re)start the child; report the outcome."""
        self.revision = revision
        new_overrides = payload_env(values)
        if self.child is not None and self.fingerprint(new_overrides) == self.running_fp:
            # The revision is global: unrelated settings bump it. Avoid needless LLM downtime.
            self.overrides = new_overrides
            print(f"llm-gateway: revision {revision} has no llm changes; no restart", flush=True)
            self.report(True)
            return
        self.overrides = new_overrides
        print(f"llm-gateway: applying revision {revision} (keys: {sorted(values)})", flush=True)
        try:
            self.stop_child()
            self.start_child()
        except Exception as exc:
            print(f"llm-gateway: apply failed ({type(exc).__name__})", flush=True)
            self.report(False, "apply_failed")
            return
        self.report(True)

    # --- main loop -----------------------------------------------------------------------
    def request_stop(self, signum: int) -> None:
        self.stop_signal = signum

    @staticmethod
    def _code(rc: int | None) -> int:
        rc = rc or 0
        return 128 - rc if rc < 0 else rc

    def run(self) -> int:
        fetched = self.fetch()
        if fetched is not None:
            self.revision, values = fetched
            self.overrides = payload_env(values)
            print(f"llm-gateway: config revision {self.revision}", flush=True)
        else:
            print("llm-gateway: starting from env", flush=True)
        try:
            self.start_child()
        except Exception as exc:
            print(f"llm-gateway: cannot start litellm ({type(exc).__name__})", flush=True)
            self.report(False, "start_failed")
            return 1
        self.report(True)
        next_poll = self.clock() + self.poll_seconds
        while True:
            if self.stop_signal is not None:
                return self._code(self.stop_child())
            rc = self.child.poll() if self.child is not None else 1
            if rc is not None:
                print(f"llm-gateway: litellm exited with {rc}", flush=True)
                self.report(False, "child_exited")
                return self._code(rc)
            if self.remote and self.clock() >= next_poll:
                next_poll = self.clock() + self.poll_seconds
                new = self.fetch()
                if new is not None:
                    self.apply(*new)
            self.sleep(TICK)


def main() -> int:
    sup = Supervisor(os.environ)
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda signum, _frame: sup.request_stop(signum))
    return sup.run()


if __name__ == "__main__":
    sys.exit(main())
