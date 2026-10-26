"""Slash commands: parsing and execution. Replies use the frozen texts from ``ports``."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from agent.ports import (
    BAD_TOOL_ARGS_TEXT,
    LINK_ALREADY_TEXT,
    LINK_COOLDOWN_TEXT,
    LINK_INVALID_TEXT,
    LINK_OK_PREFIX,
    NOT_LINKED_TEXT,
    ORG_MANAGED_TEXT,
    TOOLS_NOT_ALLOWED_TEXT,
    TOOLS_UNAVAILABLE_TEXT,
    UNKNOWN_TOOL_TEXT,
    UNLINKED_TEXT,
    IdentityStore,
    LinkedUser,
    MemoryStore,
    RedeemResult,
    ToolCall,
    ToolError,
    ToolNotConnectedError,
)
from agent.tool_flow import Reply, ToolContext, connect_reply, propose
from agent.tool_formatting import render_connections, render_proposal, render_result
from agent.tools import catalog
from cb_common.chat import InboundChatMessage
from cb_common.linking import hash_link_code

KNOWN_COMMANDS = frozenset(
    {
        "start",
        "help",
        "link",
        "unlink",
        "whoami",
        "reset",
        "tool",
        "connect",
        "connections",
        "disconnect",
    }
)

HELP_TEXT = (
    "I answer questions from your company's documents, with sources.\n\n"
    "Just ask a question. Until you link your account you only get public answers.\n\n"
    "To link: sign in to the web app, create a Telegram link code, then send\n"
    "/link XXXXX-XXXXX\n\n"
    "Commands:\n"
    "/link CODE - link this chat to your account\n"
    "/unlink - unlink this chat\n"
    "/whoami - show who you are linked as\n"
    "/reset - forget this conversation"
)
TOOLS_HELP_TEXT = (
    "\n\nActions (linked accounts only; anything that changes something asks you first):\n"
    "/tool SLUG {json} - run a tool, e.g. /tool GITHUB_LIST_PULL_REQUESTS {}\n"
    "/connect TOOLKIT - connect an account (gmail, googlecalendar, github)\n"
    "/connections - show your connected accounts\n"
    "/disconnect TOOLKIT - remove a connection"
)
RESET_TEXT = "Conversation cleared."
TOOLKIT_USAGE_TEXT = "Usage: /{command} TOOLKIT (one of: {toolkits})"


@dataclass(frozen=True)
class Command:
    name: str
    args: str


def parse_command(text: str) -> Command | None:
    """``/name[@bot] args`` -> Command; None when the text is not a command."""
    stripped = text.strip()
    if not stripped.startswith("/"):
        return None
    head, _, rest = stripped.partition(" ")
    name = head[1:].split("@", 1)[0].lower()
    if not name:
        return None
    return Command(name=name, args=rest.strip())


async def execute_command(
    cmd: Command,
    msg: InboundChatMessage,
    *,
    identities: IdentityStore,
    memory: MemoryStore,
    user: LinkedUser | None,
    link_max_failures: int = 5,
    link_failure_window_minutes: int = 15,
    tools: ToolContext | None = None,
    tools_configured: bool = False,
) -> Reply:
    """``tools`` is set only for a linked, active user when tools are configured;
    ``tools_configured`` (tools exist in this deployment) only decides whether /help lists them."""
    return await _execute(
        cmd,
        msg,
        identities=identities,
        memory=memory,
        user=user,
        link_max_failures=link_max_failures,
        link_failure_window_minutes=link_failure_window_minutes,
        tools=tools,
        tools_configured=tools_configured,
    )


async def _execute(
    cmd: Command,
    msg: InboundChatMessage,
    *,
    identities: IdentityStore,
    memory: MemoryStore,
    user: LinkedUser | None,
    link_max_failures: int,
    link_failure_window_minutes: int,
    tools: ToolContext | None,
    tools_configured: bool,
) -> Reply:
    channel, ext = msg.channel, msg.external_user_id
    match cmd.name:
        # A t.me/<bot>?start=CODE link (from the dashboard) arrives as "/start CODE".
        case "link" | "start" if cmd.name == "link" or cmd.args:
            return Reply(
                await _link(
                    cmd,
                    msg,
                    identities,
                    memory,
                    link_max_failures,
                    link_failure_window_minutes,
                )
            )
        case "unlink":
            removed = await identities.unlink(channel, ext)
            await memory.clear(channel, msg.conversation_ref)
            return Reply(UNLINKED_TEXT if removed else NOT_LINKED_TEXT)
        case "whoami":
            if user is None:
                return Reply(NOT_LINKED_TEXT)
            return Reply(f"Linked as {user.email} ({user.status}).")
        case "reset":
            await memory.clear(channel, msg.conversation_ref)
            return Reply(RESET_TEXT)
        case "tool" | "connect" | "connections" | "disconnect":
            if tools is None:
                return Reply(TOOLS_NOT_ALLOWED_TEXT)
            return await _tool_command(cmd, msg, tools)
        case _:  # start, help and anything unknown
            return Reply(HELP_TEXT + (TOOLS_HELP_TEXT if tools_configured else ""))


async def _tool_command(cmd: Command, msg: InboundChatMessage, ctx: ToolContext) -> Reply:
    match cmd.name:
        case "tool":
            return await _tool(cmd.args, msg, ctx)
        case "connections":
            try:
                conns = await ctx.gateway.connections(ctx.user_id, ctx.toolkits)
            except ToolError:
                return Reply(TOOLS_UNAVAILABLE_TEXT)
            return Reply(render_connections(conns))
        case "connect":
            if _denied_arg(cmd.args, ctx):
                return Reply(TOOLS_NOT_ALLOWED_TEXT)
            toolkit = _toolkit_arg(cmd.args, ctx)
            if toolkit is None:
                return Reply(_toolkit_usage("connect", ctx))
            if ctx.is_org(toolkit):
                return Reply(ORG_MANAGED_TEXT.format(label=catalog.TOOLKIT_LABELS[toolkit]))
            reply = await connect_reply(ctx, toolkit)
            if reply.text != TOOLS_UNAVAILABLE_TEXT:
                await ctx.audit.record_tool(ctx.user_id, "tool.connect", toolkit=toolkit, ok=True)
            return reply
        case _:  # disconnect
            if _denied_arg(cmd.args, ctx):
                return Reply(TOOLS_NOT_ALLOWED_TEXT)
            toolkit = _toolkit_arg(cmd.args, ctx)
            if toolkit is None:
                return Reply(_toolkit_usage("disconnect", ctx))
            label = catalog.TOOLKIT_LABELS[toolkit]
            if ctx.is_org(toolkit):
                return Reply(ORG_MANAGED_TEXT.format(label=label))
            try:
                removed = await ctx.gateway.disconnect(ctx.user_id, toolkit)
            except ToolError:
                return Reply(TOOLS_UNAVAILABLE_TEXT)
            await ctx.audit.record_tool(ctx.user_id, "tool.disconnect", toolkit=toolkit, ok=removed)
            return Reply(f"Disconnected {label}." if removed else f"{label} was not connected.")


def _toolkit_usage(command: str, ctx: ToolContext) -> str:
    return TOOLKIT_USAGE_TEXT.format(command=command, toolkits=", ".join(ctx.toolkits))


def _denied_arg(args: str, ctx: ToolContext) -> bool:
    return args.strip().lower() in ctx.denied


def _toolkit_arg(args: str, ctx: ToolContext) -> str | None:
    name = args.strip().lower()
    return name if name in ctx.toolkits and name in catalog.TOOLKIT_LABELS else None


async def _tool(args: str, msg: InboundChatMessage, ctx: ToolContext) -> Reply:
    """``/tool SLUG {json}``: reads run at once, writes wait for approval."""
    slug, _, raw = args.strip().partition(" ")
    slug = slug.upper()
    if not slug:
        return Reply(BAD_TOOL_ARGS_TEXT)
    toolkit = catalog.toolkit_of(slug)
    if toolkit is not None and toolkit in ctx.denied:
        return Reply(TOOLS_NOT_ALLOWED_TEXT)
    if toolkit is None or toolkit not in ctx.toolkits:
        return Reply(UNKNOWN_TOOL_TEXT)
    arguments: object = {}
    if raw.strip():
        try:
            arguments = json.loads(raw)
        except ValueError:
            return Reply(BAD_TOOL_ARGS_TEXT)
    if not isinstance(arguments, dict):
        return Reply(BAD_TOOL_ARGS_TEXT)
    call = ToolCall(slug=slug, arguments=arguments)
    if catalog.is_write(slug):
        if not ctx.can_write(toolkit):  # read-only access for this user
            return Reply(TOOLS_NOT_ALLOWED_TEXT)
        return await propose(ctx, msg, call, toolkit, render_proposal(call))
    async with ctx.spans.span(
        "tool.read", user_id=ctx.user_id, tool_slug=slug, toolkit=toolkit
    ) as span:
        try:
            result = await ctx.gateway.execute(ctx.user_id, call)
        except ToolNotConnectedError as exc:
            span.set(outcome="not_connected")
            return await connect_reply(ctx, exc.toolkit)
        except ToolError:
            span.set(outcome="unavailable")
            return Reply(TOOLS_UNAVAILABLE_TEXT)
        span.set(outcome="ok" if result.ok else "failed")
    return Reply(render_result(call, result), "answer")


async def _link(
    cmd: Command,
    msg: InboundChatMessage,
    identities: IdentityStore,
    memory: MemoryStore,
    max_failures: int,
    window_minutes: int,
) -> str:
    channel, ext = msg.channel, msg.external_user_id
    since = datetime.now(UTC) - timedelta(minutes=window_minutes)
    if await identities.failed_link_attempts(channel, ext, since) >= max_failures:
        return LINK_COOLDOWN_TEXT
    code_hash = hash_link_code(cmd.args) if cmd.args else None
    if code_hash is None:
        await identities.record_failed_link_attempt(channel, ext)
        return LINK_INVALID_TEXT
    result, _ = await identities.redeem(channel, ext, code_hash)
    if result is RedeemResult.ALREADY_LINKED:
        return LINK_ALREADY_TEXT
    if result is not RedeemResult.OK:
        await identities.record_failed_link_attempt(channel, ext)
        return LINK_INVALID_TEXT
    await memory.clear(channel, msg.conversation_ref)
    linked = await identities.resolve(channel, ext)
    if linked is None:  # redeemed but cannot read it back: still linked
        return f"{LINK_OK_PREFIX}your account"
    return f"{LINK_OK_PREFIX}{linked.email}"
