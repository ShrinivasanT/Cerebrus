"""Sanity checks for the demo Drive corpus (``infra/demo/drive``)."""

from __future__ import annotations

from pathlib import Path

import pytest
from docx import Document
from openpyxl import load_workbook
from pypdf import PdfReader

from cb_connectors.google_drive.manifest import Manifest, ManifestItem

DRIVE = Path(__file__).resolve().parents[1] / "infra" / "demo" / "drive"
KEYWORDS = ("robot arm", "gripper", "torque")
FOLDERS = {"fld_engineering", "fld_hr", "fld_payroll", "fld_public"}
SENTINEL = "ZQX-RESTRICTED-7731"
FILES = {
    "doc_robot_arm",
    "docx_onboarding",
    "slides_q3_roadmap",
    "sheet_salary_bands",
    "pdf_press_kit",
    "txt_link_only_notes",
    "pdf_vendor_contract",
    "png_logo",
    "doc_old_draft",
    "form_feedback",
}


@pytest.fixture(scope="module")
def manifest() -> Manifest:
    return Manifest.load(DRIVE / "manifest.json")


def _by_id(manifest: Manifest) -> dict[str, ManifestItem]:
    return {item.id: item for item in manifest.items}


def _content_items(manifest: Manifest) -> list[ManifestItem]:
    return [i for i in manifest.items if i.content_file]


def test_manifest_basics(manifest: Manifest) -> None:
    assert manifest.domain == "demo.test"
    assert manifest.crawler_email == "crawler@demo.test"


def test_content_files_exist(manifest: Manifest) -> None:
    for item in _content_items(manifest):
        assert item.content_file is not None
        assert (DRIVE / item.content_file).is_file(), item.id
        assert item.content_mime_type, item.id


def test_fixed_ids_and_tree(manifest: Manifest) -> None:
    items = _by_id(manifest)
    assert len(items) == len(manifest.items)
    assert set(items) == FOLDERS | FILES
    assert all(items[i].is_folder for i in FOLDERS)
    assert items["fld_payroll"].parents == ["fld_hr"]
    for item in items.values():
        assert len(item.parents) <= 1
        # Every parent exists and is a folder; walking up terminates (no cycles).
        seen = {item.id}
        cur = item
        while cur.parents:
            parent = items[cur.parents[0]]
            assert parent.is_folder
            assert parent.id not in seen
            seen.add(parent.id)
            cur = parent


def test_permissions_per_plan(manifest: Manifest) -> None:
    items = _by_id(manifest)
    for item in items.values():
        assert any(p.type == "user" and p.role == "owner" for p in item.permissions), item.id
    assert items["doc_old_draft"].trashed
    assert items["pdf_vendor_contract"].permissions_error == "forbidden"
    link_only = [p for p in items["txt_link_only_notes"].permissions if p.type == "anyone"]
    assert link_only and not link_only[0].allow_file_discovery
    press = [p for p in items["pdf_press_kit"].permissions if p.type == "anyone"]
    assert press and press[0].allow_file_discovery


def test_pdfs_extractable(manifest: Manifest) -> None:
    pdfs = [i for i in _content_items(manifest) if i.mime_type == "application/pdf"]
    assert len(pdfs) == 2
    for item in pdfs:
        assert item.content_file is not None
        text = PdfReader(DRIVE / item.content_file).pages[0].extract_text()
        assert "Acme Robotics" in text, item.id


def test_docx_and_xlsx_open() -> None:
    doc = Document(str(DRIVE / "files" / "onboarding_guide.docx"))
    assert any("Onboarding" in p.text for p in doc.paragraphs)
    wb = load_workbook(DRIVE / "files" / "salary_bands.xlsx")
    assert len(wb.sheetnames) == 2


def test_keywords_only_in_robot_arm_doc(manifest: Manifest) -> None:
    texts: dict[str, str] = {}
    for item in _content_items(manifest):
        assert item.content_file is not None
        path = DRIVE / item.content_file
        if item.mime_type == "application/pdf":
            texts[item.id] = PdfReader(path).pages[0].extract_text()
        elif path.suffix in {".md", ".txt"}:
            texts[item.id] = path.read_text()
    robot = texts["doc_robot_arm"].lower()
    for word in KEYWORDS:
        assert robot.count(word) >= 2, word
    for item_id, text in texts.items():
        if item_id != "doc_robot_arm":
            assert not any(w in text.lower() for w in KEYWORDS), item_id


def test_total_size_under_limit() -> None:
    total = sum(p.stat().st_size for p in DRIVE.rglob("*") if p.is_file())
    assert total < 400 * 1024


def _members(manifest: Manifest, group: str, seen: frozenset[str] = frozenset()) -> set[str]:
    """Users of ``group`` with nested groups expanded."""
    groups = {g.email: g for g in manifest.groups}
    out: set[str] = set()
    for m in groups[group].members:
        if m.type == "user":
            out.add(m.email)
        elif m.email not in seen:
            out |= _members(manifest, m.email, seen | {group})
    return out


def test_groups_are_valid_and_nested(manifest: Manifest) -> None:
    groups = {g.email: g for g in manifest.groups}
    assert set(groups) == {"eng@demo.test", "robotics@demo.test", "hr@demo.test"}
    for g in groups.values():
        for m in g.members:
            assert m.email.endswith("@demo.test")
            if m.type == "group":
                assert m.email in groups
    assert _members(manifest, "eng@demo.test") == {"alice@demo.test", "bob@demo.test"}
    assert _members(manifest, "hr@demo.test") == {"harry@demo.test"}


def test_public_folder(manifest: Manifest) -> None:
    items = _by_id(manifest)
    public = items["fld_public"]
    assert public.is_folder and public.parents == []
    assert any(p.type == "domain" and p.domain == "demo.test" for p in public.permissions)
    assert items["pdf_press_kit"].parents == ["fld_public"]


def test_sentinel_only_in_salary_bands(manifest: Manifest) -> None:
    found: set[str] = set()
    for item in _content_items(manifest):
        assert item.content_file is not None
        path = DRIVE / item.content_file
        if path.suffix == ".xlsx":
            wb = load_workbook(path)
            text = " ".join(
                str(c.value) for ws in wb for row in ws.iter_rows() for c in row if c.value
            )
        elif path.suffix == ".pdf":
            text = " ".join(page.extract_text() for page in PdfReader(path).pages)
        elif path.suffix == ".docx":
            text = " ".join(p.text for p in Document(str(path)).paragraphs)
        elif path.suffix in {".md", ".txt"}:
            text = path.read_text()
        else:
            continue
        if SENTINEL in text:
            found.add(item.id)
    assert found == {"sheet_salary_bands"}
