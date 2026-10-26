"""Mutate the fake demo Drive so the change flow can be shown live (`make demo-drive`).

Runs INSIDE the brain-worker container (the Makefile pipes this file to `python -` there), so it
sees the same manifest and the same state overlay as the worker:
    DEMO_DRIVE_MANIFEST  default /app/infra/demo/drive/manifest.json
    DEMO_DRIVE_STATE     default /var/lib/brain/demo-drive-state.json   (brain_state volume)
Every mutation lands in the fake change feed; the scheduler picks it up on its next poll.

    make demo-drive ARGS="list"
    make demo-drive ARGS="edit doc_robot_arm 'Gripper torque is now 12 Nm'"
    make demo-drive ARGS="share docx_onboarding user alice@demo.test"
    make demo-drive ARGS="share pdf_press_kit anyone --link-only"
    make demo-drive ARGS="unshare docx_onboarding user alice@demo.test"
    make demo-drive ARGS="trash doc_robot_arm"
    make demo-drive ARGS="move txt_link_only_notes fld_hr"
"""

import argparse
import io
import os
import sys
from pathlib import Path

from cb_connectors.google_drive import FakeDriveClient
from cb_connectors.google_drive.manifest import Manifest, ManifestPermission

DEFAULT_MANIFEST = "/app/infra/demo/drive/manifest.json"
DEFAULT_STATE = "/var/lib/brain/demo-drive-state.json"
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
TEXT_MIMES = {
    "application/vnd.google-apps.document",  # exported as markdown
    "text/plain",
    "text/markdown",
}


def content_for(mime_type: str, text: str) -> bytes:
    """New content in the file's own format, as Drive would serve it."""
    if mime_type in TEXT_MIMES:
        return text.encode()
    if mime_type == DOCX_MIME:
        import docx  # python-docx ships in the brain image

        document = docx.Document()
        document.add_paragraph(text)
        buf = io.BytesIO()
        document.save(buf)
        return buf.getvalue()
    raise SystemExit(f"error: edit supports Google Docs, text and .docx files, not {mime_type}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="demo_drive", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)

    edit = sub.add_parser("edit", help="replace a file's content with TEXT (Docs, text, .docx)")
    edit.add_argument("id")
    edit.add_argument("text")

    share = sub.add_parser("share", help="add a permission")
    share.add_argument("id")
    share.add_argument("type", choices=["user", "group", "domain", "anyone"])
    share.add_argument("principal", nargs="?", help="email (user/group) or domain (domain)")
    share.add_argument(
        "--link-only",
        action="store_true",
        help="domain/anyone: reachable by link, not discoverable",
    )

    unshare = sub.add_parser("unshare", help="remove a permission")
    unshare.add_argument("id")
    unshare.add_argument("type", choices=["user", "group", "domain", "anyone"])
    unshare.add_argument("principal", nargs="?", help="email (user/group) or domain (domain)")

    for name, text in (("trash", "move a file to the trash"), ("delete", "delete a file for good")):
        cmd = sub.add_parser(name, help=text)
        cmd.add_argument("id")

    move = sub.add_parser("move", help="move a file to another folder")
    move.add_argument("id")
    move.add_argument("parent")

    sub.add_parser("list", help="list the demo corpus file ids")
    return parser


def permission_from_args(args: argparse.Namespace) -> ManifestPermission:
    if args.type in ("user", "group") and not args.principal:
        raise SystemExit(f"error: '{args.type}' needs an email")
    if args.type == "domain" and not args.principal:
        raise SystemExit("error: 'domain' needs a domain name")
    return ManifestPermission(
        type=args.type,
        email=args.principal if args.type in ("user", "group") else None,
        domain=args.principal if args.type == "domain" else None,
        allow_file_discovery=not args.link_only,
    )


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    manifest_path = Path(os.environ.get("DEMO_DRIVE_MANIFEST", DEFAULT_MANIFEST))
    state_path = Path(os.environ.get("DEMO_DRIVE_STATE", DEFAULT_STATE))
    client = FakeDriveClient(manifest_path, state_path)

    match args.command:
        case "list":
            # The base corpus (ids to use below); mutations live in the state overlay.
            for item in Manifest.load(manifest_path).items:
                flag = " (trashed in manifest)" if item.trashed else ""
                print(f"{item.id:<24} {item.mime_type:<48} {item.name}{flag}")
            print(
                f"state overlay: {state_path} ({'present' if state_path.exists() else 'none yet'})"
            )
            return 0
        case "edit":
            items = {i.id: i for i in Manifest.load(manifest_path).items}
            if args.id not in items:
                raise SystemExit(f"error: unknown file id {args.id!r} (see: list)")
            client.edit(args.id, content_for(items[args.id].mime_type, args.text))
        case "share":
            client.share(args.id, permission_from_args(args))
        case "unshare":
            client.unshare(args.id, args.principal, args.type)
        case "trash":
            client.trash(args.id)
        case "delete":
            client.delete(args.id)
        case "move":
            client.move(args.id, args.parent)
    print(f"ok: {args.command} {args.id}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
