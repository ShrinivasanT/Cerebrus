from __future__ import annotations

from agent.ports import (
    ACTION_FAILED_TEXT,
    CONNECT_PREFIX,
    ToolCall,
    ToolkitConnection,
    ToolResult,
)
from agent.tool_formatting import (
    render_connect,
    render_connections,
    render_proposal,
    render_result,
)


def test_proposal_shows_every_argument_known_first() -> None:
    call = ToolCall(
        slug="GMAIL_SEND_EMAIL",
        arguments={
            "zeta": {"a": [1, 2]},
            "body": "Hello\nthere",
            "subject": "Hi",
            "bcc": ["spy@x.test"],
            "recipient_email": "bob@x.test",
            "alpha": 5,
        },
    )
    text = render_proposal(call)
    assert text.startswith("Approve this action? — Gmail: send email\n\n")
    for needle in (
        "recipient_email: bob@x.test",
        'bcc: ["spy@x.test"]',
        "subject: Hi",
        "body:\nHello\nthere",
        'zeta: {"a":[1,2]}',
        "alpha: 5",
    ):
        assert needle in text
    order = [
        text.index(k) for k in ("recipient_email", "bcc:", "subject", "body:", "zeta", "alpha")
    ]
    assert order == sorted(order)


def test_proposal_truncates_long_values_with_marker() -> None:
    call = ToolCall(slug="GMAIL_SEND_EMAIL", arguments={"body": "x" * 3000, "note": "y" * 1000})
    text = render_proposal(call)
    assert "(+1500 more characters)" in text
    assert "y" * 300 not in text
    assert "note: " + "y" * 299 + "…" in text
    assert len(text) <= 4096


def test_proposal_many_arguments_all_keys_still_visible_and_bounded() -> None:
    args = {f"key{i:03d}": "v" * 400 for i in range(60)}
    text = render_proposal(ToolCall(slug="GITHUB_CREATE_AN_ISSUE", arguments=args))
    assert len(text) <= 4096
    assert "key000" in text
    assert "key059" in text


def test_proposal_strips_control_and_bidi_chars() -> None:
    call = ToolCall(
        slug="GITHUB_CREATE_AN_ISSUE",
        arguments={"title": "a\x00b‮c​d", "body": "x\x1b[31m\ry"},
    )
    text = render_proposal(call)
    for bad in ("\x00", "‮", "​", "\x1b", "\r"):
        assert bad not in text
    assert "title: abcd" in text


def test_proposal_no_arguments_and_unknown_slug() -> None:
    assert "(no arguments)" in render_proposal(ToolCall(slug="GITHUB_CREATE_AN_ISSUE"))
    text = render_proposal(ToolCall(slug="WEIRD\x00_TOOL", arguments={"a": 1}))
    assert text.startswith("Approve this action? — WEIRD_TOOL")
    assert "a: 1" in text


def test_result_failure_has_fixed_text_and_safe_error() -> None:
    call = ToolCall(slug="GMAIL_FETCH_EMAILS")
    assert render_result(call, ToolResult(ok=False)) == ACTION_FAILED_TEXT
    text = render_result(call, ToolResult(ok=False, error="not connected\x00" + "e" * 500))
    assert text.startswith(ACTION_FAILED_TEXT + " not connected")
    assert len(text) < 260


def test_result_write_done_with_reference() -> None:
    call = ToolCall(slug="GITHUB_CREATE_AN_ISSUE")
    res = ToolResult(ok=True, data={"data": {"html_url": "https://github.test/a/b/issues/3"}})
    assert render_result(call, res) == "Done. https://github.test/a/b/issues/3"
    assert render_result(call, ToolResult(ok=True, data=None)) == "Done."


def test_result_emails_events_issues() -> None:
    emails = ToolResult(
        ok=True,
        data={"messages": [{"from": "a@x.test", "subject": "Hello", "date": "Mon"}]},
    )
    assert render_result(ToolCall(slug="GMAIL_FETCH_EMAILS"), emails) == "a@x.test · Hello · Mon"
    events = ToolResult(
        ok=True, data=[{"start": {"dateTime": "2026-01-01T10:00"}, "summary": "Standup"}]
    )
    assert (
        render_result(ToolCall(slug="GOOGLECALENDAR_EVENTS_LIST"), events)
        == "2026-01-01T10:00 · Standup"
    )
    issues = ToolResult(ok=True, data={"data": [{"number": 7, "title": "Bug", "state": "open"}]})
    assert render_result(ToolCall(slug="GITHUB_LIST_REPOSITORY_ISSUES"), issues) == "#7 Bug [open]"


def test_result_list_cap_empty_and_fallback() -> None:
    many = ToolResult(ok=True, data=[{"number": i, "title": "T"} for i in range(15)])
    text = render_result(ToolCall(slug="GITHUB_LIST_PULL_REQUESTS"), many)
    assert text.count("\n") == 10
    assert text.endswith("… and 5 more")
    assert render_result(
        ToolCall(slug="GITHUB_LIST_PULL_REQUESTS"), ToolResult(ok=True, data=[])
    ) == ("No results.")
    odd = ToolResult(ok=True, data={"x": "y" * 5000})
    text = render_result(ToolCall(slug="GMAIL_FETCH_EMAILS"), odd)
    assert text.startswith('{"x": "yyy')
    assert len(text) <= 1500


def test_connect_and_connections() -> None:
    assert render_connect("gmail") == CONNECT_PREFIX + "Gmail"
    assert render_connect("other") == CONNECT_PREFIX + "other"
    conns = [
        ToolkitConnection(toolkit="gmail", connected=True),
        ToolkitConnection(toolkit="github", connected=False),
    ]
    assert render_connections(conns) == "Gmail: connected\nGitHub: not connected"
    assert render_connections([])
