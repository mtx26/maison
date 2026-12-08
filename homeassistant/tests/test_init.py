"""Lia's card: served by the integration and loaded on every dashboard page."""

from __future__ import annotations

from pathlib import Path

from homeassistant.components.frontend import DATA_EXTRA_MODULE_URL
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

import custom_components.lia as lia
from custom_components.lia.const import CARD_URL, DOMAIN

CARD_FILE = Path(lia.__file__).parent / "frontend" / "lia-card.js"


def test_the_card_ships_with_the_integration() -> None:
    assert CARD_FILE.is_file()


async def test_the_card_is_served_and_loaded_by_the_frontend(hass: HomeAssistant) -> None:
    assert await async_setup_component(hass, DOMAIN, {})

    (paths,) = hass.http.async_register_static_paths.await_args.args  # type: ignore[union-attr]
    (static,) = paths
    assert (static.url_path, static.path) == (CARD_URL, str(CARD_FILE))
    assert CARD_URL in hass.data[DATA_EXTRA_MODULE_URL].urls
