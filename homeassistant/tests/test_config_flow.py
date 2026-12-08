"""Config, reauth and options flows (Lia mocked)."""

from __future__ import annotations

import pytest
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_API_TOKEN, CONF_URL, CONF_VERIFY_SSL
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.lia.const import CONF_LLM_MODEL, DOMAIN

from .conftest import BASE, LLM_STATE, TOKEN, calls

USER = {CONF_URL: f"{BASE}/", CONF_API_TOKEN: TOKEN, CONF_VERIFY_SSL: True}


async def test_user_step_creates_the_entry(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(f"{BASE}/v1/llm", json=LLM_STATE)
    flow = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], USER)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_URL: BASE, CONF_API_TOKEN: TOKEN, CONF_VERIFY_SSL: True}
    assert calls(aioclient_mock, "GET", "/v1/llm")[0][3]["Authorization"] == f"Bearer {TOKEN}"


@pytest.mark.parametrize(
    ("status", "error"), [(401, "invalid_auth"), (503, "cannot_connect"), (418, "unknown")]
)
async def test_user_step_errors(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, status: int, error: str
) -> None:
    aioclient_mock.get(f"{BASE}/v1/llm", status=status)
    flow = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], USER)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}
    bad = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {**USER, CONF_URL: "ftp://lia"}
    )
    assert bad["errors"] == {CONF_URL: "invalid_url"}


async def test_reauth_updates_the_token(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, init_integration: MockConfigEntry
) -> None:
    result = await init_integration.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    done = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_TOKEN: "new-token"}
    )
    assert done["type"] is FlowResultType.ABORT and done["reason"] == "reauth_successful"
    assert init_integration.data[CONF_API_TOKEN] == "new-token"


async def test_a_rejected_token_starts_reauth(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, mock_config_entry: MockConfigEntry
) -> None:
    aioclient_mock.get(f"{BASE}/v1/llm", status=401)
    mock_config_entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert mock_config_entry.state is config_entries.ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [flow["context"]["source"] for flow in flows] == ["reauth"]


async def test_options_choose_the_model(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, init_integration: MockConfigEntry
) -> None:
    aioclient_mock.put(f"{BASE}/v1/llm", json={**LLM_STATE, "model": "gemini-3.5-flash"})
    result = await hass.config_entries.options.async_init(init_integration.entry_id)
    assert result["step_id"] == "init"
    done = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_LLM_MODEL: "gemini-3.5-flash"}
    )
    assert done["type"] is FlowResultType.CREATE_ENTRY
    assert calls(aioclient_mock, "PUT", "/v1/llm")[0][2] == {"model": "gemini-3.5-flash"}


async def test_options_report_a_refused_model(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, init_integration: MockConfigEntry
) -> None:
    aioclient_mock.put(f"{BASE}/v1/llm", status=422, json={"detail": "modèle inaccessible"})
    result = await hass.config_entries.options.async_init(init_integration.entry_id)
    refused = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_LLM_MODEL: "gemini-3.5-flash"}
    )
    assert refused["errors"] == {CONF_LLM_MODEL: "model_unavailable"}


async def test_options_without_gemini(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, init_integration: MockConfigEntry
) -> None:
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{BASE}/v1/llm", json={**LLM_STATE, "enabled": False, "models": []})
    result = await hass.config_entries.options.async_init(init_integration.entry_id)
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "llm_disabled"


async def test_options_of_an_entry_that_did_not_load(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, mock_config_entry: MockConfigEntry
) -> None:
    """Lia unreachable at start: the entry retries, and its options say so (no crash)."""
    aioclient_mock.get(f"{BASE}/v1/llm", status=503)
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "cannot_connect"
