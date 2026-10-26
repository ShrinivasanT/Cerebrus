"""Export / skip decisions."""

import pytest

from cb_connectors.google_drive.export import ContentPlan, content_plan, is_native, skip_reason

G = "application/vnd.google-apps."
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@pytest.mark.parametrize(
    ("mime", "plan"),
    [
        (G + "document", ContentPlan("export", "text/markdown")),
        (G + "spreadsheet", ContentPlan("export", XLSX)),
        (G + "presentation", ContentPlan("export", "text/plain")),
        ("application/pdf", ContentPlan("download", "application/pdf")),
        ("text/plain", ContentPlan("download", "text/plain")),
    ],
)
def test_supported(mime: str, plan: ContentPlan) -> None:
    assert skip_reason(mime) is None
    assert content_plan(mime) == plan


@pytest.mark.parametrize(
    "mime",
    [
        G + "folder",
        G + "shortcut",
        G + "form",
        G + "site",
        G + "drawing",
        G + "map",
        G + "somethingnew",
        "image/png",
        "image/jpeg",
        "video/mp4",
        None,
        "",
    ],
)
def test_unsupported_has_reason(mime: str | None) -> None:
    assert skip_reason(mime)
    assert content_plan(mime) is None


def test_is_native() -> None:
    assert is_native(G + "document")
    assert not is_native("application/pdf")
    assert not is_native(None)
