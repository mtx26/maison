"""Hassfest/HACS-like static checks that run locally (the CI also runs hassfest and HACS)."""

from __future__ import annotations

import json
import re
import struct
from pathlib import Path
from typing import Any

from custom_components.lia.const import DOMAIN

REPO = Path(__file__).parents[2]
COMPONENT = REPO / "custom_components" / DOMAIN


def _json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))  # type: ignore[no-any-return]


def _leaves(data: Any, prefix: str = "") -> dict[str, str]:
    if isinstance(data, str):
        return {prefix: data}
    out: dict[str, str] = {}
    for key, value in data.items():
        out |= _leaves(value, f"{prefix}.{key}")
    return out


def test_manifest() -> None:
    """Hassfest key order (domain, name, then sorted), one version with the test project."""
    manifest = _json(COMPONENT / "manifest.json")
    keys = list(manifest)
    assert keys[:2] == ["domain", "name"] and keys[2:] == sorted(keys[2:])
    assert manifest["domain"] == DOMAIN and manifest["config_flow"] is True
    assert "conversation" in manifest["dependencies"]
    project = re.search(
        r'^version = "([^"]+)"', (REPO / "homeassistant/pyproject.toml").read_text(), re.M
    )
    assert project is not None and manifest["version"] == project.group(1)


def test_brand_images() -> None:
    """brand/ holds PNG icons of the expected sizes (custom integration brand folder)."""
    for name, size in (
        ("icon.png", 256),
        ("icon@2x.png", 512),
        ("dark_icon.png", 256),
        ("dark_icon@2x.png", 512),
    ):
        data = (COMPONENT / "brand" / name).read_bytes()
        assert data[:8] == b"\x89PNG\r\n\x1a\n", name
        assert struct.unpack(">II", data[16:24]) == (size, size), name


def test_translations_have_identical_keys_and_placeholders() -> None:
    """strings.json equals en.json; fr.json has the same keys and placeholders."""
    strings = _json(COMPONENT / "strings.json")
    assert strings == _json(COMPONENT / "translations" / "en.json")
    fr = _leaves(_json(COMPONENT / "translations" / "fr.json"))
    en = _leaves(strings)
    assert set(en) == set(fr)
    for key, text in en.items():
        assert set(re.findall(r"{(\w+)}", text)) == set(re.findall(r"{(\w+)}", fr[key])), key


def test_no_business_action() -> None:
    """The conversation is the only way to change data: no service action, no button."""
    strings = _json(COMPONENT / "strings.json")
    assert "services" not in strings and "button" not in strings.get("entity", {})
    assert not (COMPONENT / "services.yaml").exists()
