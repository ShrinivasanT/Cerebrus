"""Unit tests (no DB) for the sources schemas and config-level helpers."""

import pytest
from pydantic import ValidationError

from control_plane.schemas.sources import (
    SourceCreate,
    SourcePatch,
    classification_changed,
    config_levels,
)


def test_config_levels_collects_default_and_rule_levels() -> None:
    cfg = {
        "default_level": "internal",
        "folder_rules": [
            {"folder_id": "a", "level": "restricted"},
            {"folder_id": "b", "level": "internal"},
        ],
    }
    assert config_levels(cfg) == {"internal", "restricted"}
    assert config_levels({}) == set()


def test_config_levels_ignores_malformed_rules_and_stringifies() -> None:
    assert config_levels({"folder_rules": "oops"}) == set()
    assert config_levels({"default_level": 3, "folder_rules": ["x", {"folder_id": "a"}]}) == {"3"}


def test_classification_changed() -> None:
    base = {"default_level": "internal", "folder_rules": [{"folder_id": "a", "level": "x"}]}
    assert not classification_changed(base, {**base, "shared_drive_ids": ["d"]})
    assert classification_changed(base, {**base, "default_level": "public"})
    assert classification_changed(base, {**base, "folder_rules": []})
    assert classification_changed(
        base, {**base, "folder_rules": [{"folder_id": "a", "level": "y"}]}
    )
    assert classification_changed(base, {"default_level": "internal"})


def test_create_schema_defaults_and_blank_name() -> None:
    src = SourceCreate(type="fake", name="  Drive  ")
    assert src.name == "Drive" and src.enabled is False and src.config == {}
    for name in ("", "   "):
        with pytest.raises(ValidationError):
            SourceCreate(type="fake", name=name)


def test_patch_schema() -> None:
    assert SourcePatch().model_dump(exclude_unset=True) == {}
    assert SourcePatch(name=" x ").name == "x"
    with pytest.raises(ValidationError):
        SourcePatch(name=" ")
