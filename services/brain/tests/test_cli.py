"""CLI argument parsing and output shape, with the command handlers mocked."""

import json
import uuid
from typing import Any
from unittest.mock import AsyncMock

import pytest

from brain import cli
from brain.settings import BrainSettings
from cb_common.jobs import JobType

SOURCE = uuid.uuid4()


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch) -> BrainSettings:
    s = BrainSettings(
        database_url="postgresql+asyncpg://x:y@h/db",
        rabbitmq_url="amqp://x:y@h/",
        minio_root_user="u",
        minio_root_password="p",  # type: ignore[arg-type]
    )
    monkeypatch.setattr(cli, "load_brain_settings", lambda: s)
    monkeypatch.setattr(cli, "configure_cli_logging", lambda level: None)
    return s


def run(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, str, str]:
    code = cli.main(argv)
    out = capsys.readouterr()
    return code, out.out, out.err


def test_parser_accepts_every_command() -> None:
    p = cli.build_parser()
    assert p.parse_args(["status"]).command == "status"
    for name in ("backfill", "poll", "reconcile"):
        args = p.parse_args([name, str(SOURCE)])
        assert (args.command, args.source_id) == (name, SOURCE)
    args = p.parse_args(["search-debug", "robot arm", "--source", str(SOURCE), "--limit", "3"])
    assert (args.query, args.source, args.limit) == ("robot arm", SOURCE, 3)
    args = p.parse_args(["search-debug", "q"])
    assert (args.source, args.limit) == (None, 10)


def test_parser_rejects_bad_input() -> None:
    p = cli.build_parser()
    for argv in ([], ["backfill"], ["backfill", "not-a-uuid"], ["frobnicate"], ["search-debug"]):
        with pytest.raises(SystemExit):
            p.parse_args(argv)


def test_status_prints_the_json_document(
    monkeypatch: pytest.MonkeyPatch, settings: BrainSettings, capsys: pytest.CaptureFixture[str]
) -> None:
    rows: list[dict[str, Any]] = [
        {
            "source_id": str(SOURCE),
            "name": "demo",
            "type": "google_drive",
            "enabled": True,
            "counts": {"indexed": 7, "skipped": 2, "failed": 0, "deleted": 0, "pending": 0},
            "last_poll_at": None,
            "last_error": None,
        }
    ]
    monkeypatch.setattr(cli, "run_status", AsyncMock(return_value=rows))
    code, out, _ = run(["status"], capsys)
    assert code == 0
    assert json.loads(out) == rows
    assert out.count("\n") == 1  # one document, nothing else on stdout


@pytest.mark.parametrize(
    ("command", "job_type"),
    [
        ("backfill", JobType.SOURCE_BACKFILL),
        ("poll", JobType.SOURCE_POLL_CHANGES),
        ("reconcile", JobType.SOURCE_RECONCILE),
    ],
)
def test_queue_commands_publish_and_print_queued(
    monkeypatch: pytest.MonkeyPatch,
    settings: BrainSettings,
    capsys: pytest.CaptureFixture[str],
    command: str,
    job_type: JobType,
) -> None:
    seen: dict[str, Any] = {}

    async def fake_queue(_: BrainSettings, jt: JobType, sid: uuid.UUID) -> dict[str, str]:
        seen["args"] = (jt, sid)
        return {"queued": jt.value, "source_id": str(sid)}

    monkeypatch.setattr(cli, "run_queue_job", fake_queue)
    code, out, _ = run([command, str(SOURCE)], capsys)
    assert code == 0
    assert seen["args"] == (job_type, SOURCE)
    assert json.loads(out) == {"queued": job_type.value, "source_id": str(SOURCE)}


def test_search_debug_prints_ids_titles_scores_only(
    monkeypatch: pytest.MonkeyPatch, settings: BrainSettings, capsys: pytest.CaptureFixture[str]
) -> None:
    hits = [{"external_id": "doc_robot_arm", "title": "Robot arm", "score": 0.03}]
    search = AsyncMock(return_value=hits)
    monkeypatch.setattr(cli, "run_search", search)
    code, out, _ = run(["search-debug", "robot arm gripper torque", "--limit", "5"], capsys)
    assert code == 0
    assert json.loads(out) == hits
    search.assert_awaited_once_with(settings, "robot arm gripper torque", None, 5)


def test_errors_go_to_stderr_with_exit_code_1(
    monkeypatch: pytest.MonkeyPatch, settings: BrainSettings, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "run_status", AsyncMock(side_effect=cli.CliError("no such source")))
    code, out, err = run(["status"], capsys)
    assert code == 1
    assert out == ""
    assert "no such source" in err


def test_settings_errors_do_not_print_a_traceback(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken() -> BrainSettings:
        raise cli.SettingsError("Missing required environment variable(s): DATABASE_URL")

    monkeypatch.setattr(cli, "load_brain_settings", broken)
    code, out, err = run(["status"], capsys)
    assert code == 1
    assert out == ""
    assert "DATABASE_URL" in err
