"""Unit tests for the gateway config renderer (loaded by path: the service is not a package)."""

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

_PATH = Path(__file__).resolve().parents[1] / "render_config.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("render_config_under_test", _PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


rc = _load()


def _aliases(config: dict[str, object]) -> dict[str, dict[str, str]]:
    models: list[dict[str, dict[str, str]]] = config["model_list"]  # type: ignore[assignment]
    return {str(m["model_name"]): m["litellm_params"] for m in models}  # type: ignore[misc]


def test_existing_aliases_are_rendered() -> None:
    cfg = rc.build_config(
        {
            "OPENAI_API_KEY": "k",
            "DEFAULT_CHAT_MODEL": "openai/gpt-4o-mini",
            "EMBEDDING_MODEL": "openai/text-embedding-3-small",
        }
    )
    aliases = _aliases(cfg)
    assert set(aliases) == {"chat-default", "embedding"}
    assert aliases["chat-default"] == {
        "model": "openai/gpt-4o-mini",
        "api_key": "os.environ/OPENAI_API_KEY",
    }
    assert "router_settings" not in cfg
    assert cfg["general_settings"] == {
        "master_key": "os.environ/LITELLM_MASTER_KEY",
        "database_url": "os.environ/DATABASE_URL",
    }


def test_extract_alias_follows_extraction_model() -> None:
    assert rc.ALIASES["extract"] == "EXTRACTION_MODEL"
    cfg = rc.build_config(
        {"ANTHROPIC_API_KEY": "k", "EXTRACTION_MODEL": "anthropic/claude-haiku-4-5"}
    )
    assert _aliases(cfg) == {
        "extract": {
            "model": "anthropic/claude-haiku-4-5",
            "api_key": "os.environ/ANTHROPIC_API_KEY",
        }
    }


def test_extract_skipped_when_unset_or_blank(capsys: pytest.CaptureFixture[str]) -> None:
    for env in ({"OPENAI_API_KEY": "k"}, {"OPENAI_API_KEY": "k", "EXTRACTION_MODEL": "  "}):
        assert "extract" not in _aliases(rc.build_config(env))
    assert "skipping alias 'extract' (EXTRACTION_MODEL not set)" in capsys.readouterr().out


def test_fallback_router_needs_both_chat_aliases() -> None:
    both = rc.build_config(
        {
            "OPENAI_API_KEY": "k",
            "DEFAULT_CHAT_MODEL": "openai/a",
            "FALLBACK_CHAT_MODEL": "openai/b",
        }
    )
    assert both["router_settings"] == {"fallbacks": [{"chat-default": ["chat-fallback"]}]}
    only_one = rc.build_config({"OPENAI_API_KEY": "k", "DEFAULT_CHAT_MODEL": "openai/a"})
    assert "router_settings" not in only_one


def test_missing_provider_key_skips_alias(capsys: pytest.CaptureFixture[str]) -> None:
    cfg = rc.build_config({"EXTRACTION_MODEL": "openai/gpt-4o-mini"})
    assert cfg["model_list"] == []
    assert "provider key not set" in capsys.readouterr().out


def test_bare_model_uses_the_only_configured_provider() -> None:
    cfg = rc.build_config({"OPENAI_API_KEY": "k", "EXTRACTION_MODEL": "gpt-4o-mini"})
    assert _aliases(cfg)["extract"]["model"] == "openai/gpt-4o-mini"


def test_bare_model_is_ambiguous_with_zero_or_several_keys(
    capsys: pytest.CaptureFixture[str],
) -> None:
    for env in (
        {"EXTRACTION_MODEL": "gpt-4o-mini"},
        {"OPENAI_API_KEY": "a", "GEMINI_API_KEY": "b", "EXTRACTION_MODEL": "gpt-4o-mini"},
    ):
        assert rc.build_config(env)["model_list"] == []
    assert "no provider prefix" in capsys.readouterr().out


# --- supervisor -----------------------------------------------------------------------------
import io  # noqa: E402
import json  # noqa: E402
import subprocess  # noqa: E402
import urllib.error  # noqa: E402


class FakeProc:
    def __init__(self, env: dict[str, str], ignore_term: bool = False) -> None:
        self.env = env
        self.returncode: int | None = None
        self.ignore_term = ignore_term
        self.events: list[str] = []

    def poll(self) -> int | None:
        return self.returncode

    def terminate(self) -> None:
        self.events.append("term")
        if not self.ignore_term:
            self.returncode = 0

    def kill(self) -> None:
        self.events.append("kill")
        self.returncode = -9

    def wait(self, timeout: float | None = None) -> int:
        if self.returncode is None:
            raise subprocess.TimeoutExpired("litellm", timeout or 0)
        return self.returncode


class Resp:
    def __init__(self, body: dict[str, object] | None, status: int = 200) -> None:
        self.status = status
        self._b = json.dumps(body or {}).encode()

    def read(self) -> bytes:
        return self._b

    def close(self) -> None:
        pass

    def __enter__(self) -> "Resp":
        return self

    def __exit__(self, *a: object) -> None:
        pass


class Harness:
    def __init__(self, tmp_path: Path, env: dict[str, str] | None = None) -> None:
        self.now = 0.0
        self.procs: list[FakeProc] = []
        self.requests: list[tuple[str, str, dict[str, str], bytes | None]] = []
        self.responses: list[object] = []  # Resp or Exception, consumed per GET
        self.on_sleep: list[object] = []
        self.sup = rc.Supervisor(
            env
            if env is not None
            else {
                "CONTROL_PLANE_URL": "http://cp:8000",
                "CONFIG_TOKEN_LLM_GATEWAY": "tok",
                "CONFIG_POLL_SECONDS": "10",
                "OPENAI_API_KEY": "env-key",
                "DEFAULT_CHAT_MODEL": "openai/gpt-4o-mini",
            },
            popen=self.popen,
            urlopen=self.urlopen,
            clock=lambda: self.now,
            sleep=self.sleep,
            config_path=str(tmp_path / "cfg.json"),
        )

    def popen(self, cmd: list[str], env: dict[str, str]) -> FakeProc:
        p = FakeProc(env)
        self.procs.append(p)
        return p

    def urlopen(self, req: object, timeout: float) -> Resp:
        assert timeout == 5.0
        r: Any = req
        hdrs = {k.lower(): v for k, v in r.header_items()}
        self.requests.append((r.get_method(), r.full_url, hdrs, r.data))
        if r.get_method() == "POST":
            return Resp(None, 204)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item  # type: ignore[return-value]

    def sleep(self, s: float) -> None:
        self.now += s
        if self.on_sleep:
            self.on_sleep.pop(0)()  # type: ignore[operator]

    def posts(self) -> list[dict[str, object]]:
        return [json.loads(r[3]) for r in self.requests if r[0] == "POST"]


from typing import Any  # noqa: E402


def _payload(rev: int, **values: str) -> Resp:
    return Resp({"service": "llm-gateway", "revision": rev, "values": values})


def test_boot_with_payload_puts_keys_in_child_env_not_file(tmp_path: Path) -> None:
    h = Harness(tmp_path)
    h.responses = [_payload(3, **{"llm.openai_api_key": "payload-key"})]
    h.on_sleep = [lambda: h.sup.request_stop(15)]
    code = h.sup.run()
    assert h.procs[0].env["OPENAI_API_KEY"] == "payload-key"
    assert "payload-key" not in (tmp_path / "cfg.json").read_text()
    assert "os.environ/OPENAI_API_KEY" in (tmp_path / "cfg.json").read_text()
    assert h.procs[0].events == ["term"]
    assert code == 0
    method, url, hdrs, _ = h.requests[0]
    assert (method, url) == ("GET", "http://cp:8000/internal/v1/config/llm-gateway")
    assert hdrs["authorization"] == "Bearer tok"
    assert "if-none-match" not in hdrs
    assert h.posts() == [{"revision": 3, "ok": True, "error_code": None}]


def test_no_token_uses_env_and_never_calls_network(tmp_path: Path) -> None:
    h = Harness(tmp_path, {"OPENAI_API_KEY": "k", "DEFAULT_CHAT_MODEL": "openai/gpt-4o-mini"})
    h.on_sleep = [lambda: h.sup.request_stop(2)]
    h.sup.run()
    assert h.requests == []
    assert h.procs[0].env["OPENAI_API_KEY"] == "k"
    assert "chat-default" in (tmp_path / "cfg.json").read_text()


def test_unreachable_at_boot_falls_back_then_applies_later(tmp_path: Path) -> None:
    h = Harness(tmp_path)
    h.responses = [urllib.error.URLError("down"), _payload(1, **{"llm.openai_api_key": "new"})]
    h.on_sleep = [lambda: None] * 11 + [lambda: h.sup.request_stop(15)]
    h.sup.run()
    assert len(h.procs) == 2
    assert h.procs[0].env["OPENAI_API_KEY"] == "env-key"
    assert h.procs[1].env["OPENAI_API_KEY"] == "new"
    assert h.procs[0].events == ["term"]
    assert h.posts() == [{"revision": 1, "ok": True, "error_code": None}]


def test_new_revision_restarts_and_304_does_not(tmp_path: Path) -> None:
    h = Harness(tmp_path)
    h.responses = [
        _payload(1),
        urllib.error.HTTPError("u", 304, "nm", {}, io.BytesIO()),  # type: ignore[arg-type]
        _payload(2, **{"llm.default_chat_model": "openai/gpt-4o"}),
    ]
    h.on_sleep = [lambda: None] * 25 + [lambda: h.sup.request_stop(15)]
    h.sup.run()
    gets = [r for r in h.requests if r[0] == "GET"]
    assert gets[1][2]["if-none-match"] == '"1"'
    assert gets[2][2]["if-none-match"] == '"1"'
    assert len(h.procs) == 2
    assert h.procs[1].env["DEFAULT_CHAT_MODEL"] == "openai/gpt-4o"
    assert [p["revision"] for p in h.posts()] == [1, 2]


def test_stuck_child_is_killed_after_timeout(tmp_path: Path) -> None:
    h = Harness(tmp_path)
    h.responses = [_payload(1), _payload(2, **{"llm.default_chat_model": "openai/gpt-4o"})]

    def stick() -> None:
        h.procs[0].ignore_term = True

    h.on_sleep = [stick] + [lambda: None] * 12 + [lambda: h.sup.request_stop(15)]
    h.sup.run()
    assert h.procs[0].events == ["term", "kill"]
    assert len(h.procs) == 2


def test_child_exit_code_propagates(tmp_path: Path) -> None:
    h = Harness(tmp_path, {})

    def die() -> None:
        h.procs[0].returncode = 3

    h.on_sleep = [die]
    assert h.sup.run() == 3


def test_status_report_failure_never_raises(tmp_path: Path) -> None:
    h = Harness(tmp_path)
    h.responses = [_payload(1)]

    def boom(req: object, timeout: float) -> Resp:
        if req.get_method() == "POST":
            raise OSError("down")
        return h.urlopen(req, timeout)

    h.sup.urlopen = boom
    h.on_sleep = [lambda: h.sup.request_stop(15)]
    h.sup.run()


def test_bad_secret_values_ignored_and_no_key_printed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    h = Harness(tmp_path)
    h.responses = [_payload(1, **{"llm.openai_api_key": "sekret-value", "llm.gemini_api_key": ""})]
    h.on_sleep = [lambda: h.sup.request_stop(15)]
    h.sup.run()
    assert "GEMINI_API_KEY" not in h.procs[0].env
    assert "sekret-value" not in capsys.readouterr().out


def test_new_revision_with_same_llm_values_does_not_restart(tmp_path: Path) -> None:
    h = Harness(tmp_path)
    h.responses = [
        _payload(1, **{"llm.openai_api_key": "k1", "telegram.mode": "polling"}),
        _payload(2, **{"llm.openai_api_key": "k1", "telegram.mode": "webhook"}),
    ]
    h.on_sleep = [lambda: None] * 12 + [lambda: h.sup.request_stop(15)]
    h.sup.run()
    assert len(h.procs) == 1
    assert h.procs[0].events == ["term"]  # only the final shutdown
    assert [p["revision"] for p in h.posts()] == [1, 2]
    assert all(p["ok"] for p in h.posts())
    assert h.sup.revision == 2


def test_changed_llm_key_restarts(tmp_path: Path) -> None:
    h = Harness(tmp_path)
    h.responses = [
        _payload(1, **{"llm.openai_api_key": "k1"}),
        _payload(2, **{"llm.openai_api_key": "k2"}),
    ]
    h.on_sleep = [lambda: None] * 12 + [lambda: h.sup.request_stop(15)]
    h.sup.run()
    assert len(h.procs) == 2
    assert h.procs[1].env["OPENAI_API_KEY"] == "k2"
    assert [p["revision"] for p in h.posts()] == [1, 2]


def test_late_first_payload_equal_to_env_does_not_restart(tmp_path: Path) -> None:
    h = Harness(tmp_path)
    h.responses = [urllib.error.URLError("down"), _payload(4, **{"llm.openai_api_key": "env-key"})]
    h.on_sleep = [lambda: None] * 11 + [lambda: h.sup.request_stop(15)]
    h.sup.run()
    assert len(h.procs) == 1
    assert h.posts() == [{"revision": 4, "ok": True, "error_code": None}]
