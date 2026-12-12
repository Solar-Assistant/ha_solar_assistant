"""Config-flow tests: local provisioning and the reconfigure step."""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType
from py_solar_assistant import ConnectError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.solar_assistant.const import (
    AUTH_CLOUD,
    AUTH_LOCAL,
    CONF_API_KEY,
    CONF_AUTH_METHOD,
    CONF_HOST,
    CONF_PASSWORD,
    CONF_SITE_ID,
    DOMAIN,
)

CF = "custom_components.solar_assistant.config_flow"
HOST = "192.0.2.10"
NEW_HOST = "192.0.2.11"


def _sock() -> MagicMock:
    sock = MagicMock()
    sock.close = AsyncMock()
    return sock


async def _start_reconfigure(hass, entry: MockConfigEntry):
    """Start a reconfigure flow (works back to HA 2024.11, unlike start_reconfigure_flow)."""
    return await hass.config_entries.flow.async_init(
        DOMAIN,
        context={
            "source": config_entries.SOURCE_RECONFIGURE,
            "entry_id": entry.entry_id,
        },
    )


@pytest.fixture(autouse=True)
def mock_mdns():
    """Keep the blocking mDNS lookup out of every flow test."""
    with (
        patch(
            "homeassistant.components.zeroconf.async_get_instance",
            AsyncMock(return_value=MagicMock()),
        ),
        patch(f"{CF}._mdns_site_id_sync", return_value=None),
    ):
        yield


@pytest.fixture
async def mock_setup_entry(hass):
    """Stub entry setup/unload so the post-reconfigure reload touches nothing.

    Entries are unloaded while the stubs are still active, otherwise hass
    teardown calls the real unload for an entry whose coordinator was never
    created.
    """
    with (
        patch(
            "custom_components.solar_assistant.async_setup_entry",
            AsyncMock(return_value=True),
        ),
        patch(
            "custom_components.solar_assistant.async_unload_entry",
            AsyncMock(return_value=True),
        ),
    ):
        yield
        for entry in hass.config_entries.async_entries(DOMAIN):
            await hass.config_entries.async_unload(entry.entry_id)


def _local_entry(
    hass, *, host: str = HOST, password: str = "pw", site_id: int | None = 123
) -> MockConfigEntry:
    data = {
        CONF_AUTH_METHOD: AUTH_LOCAL,
        CONF_HOST: host,
        CONF_PASSWORD: password,
    }
    if site_id is not None:
        data[CONF_SITE_ID] = site_id
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=f"SolarAssistant ({host})",
        unique_id=f"local:{host}",
        data=data,
    )
    entry.add_to_hass(hass)
    return entry


# -- provisioning --


async def test_local_flow_rejects_host_of_existing_entry(hass):
    _local_entry(hass)
    connect = AsyncMock(return_value=_sock())
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "local"}
    )
    with patch(f"{CF}.connect", connect):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: HOST, CONF_PASSWORD: "pw"}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "already_configured"}
    connect.assert_not_called()


# -- reconfigure: form --


async def test_reconfigure_form_prefills_current_host(hass):
    entry = _local_entry(hass)
    result = await _start_reconfigure(hass, entry)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["data_schema"]({})[CONF_HOST] == HOST


async def test_reconfigure_cloud_entry_aborts(hass):
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="SolarAssistant - Site",
        unique_id="cloud:1",
        data={CONF_AUTH_METHOD: AUTH_CLOUD, CONF_API_KEY: "key"},
    )
    entry.add_to_hass(hass)
    result = await _start_reconfigure(hass, entry)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_not_supported"


# -- reconfigure: success paths --


async def test_reconfigure_updates_host_title_and_site_id(hass, mock_setup_entry):
    entry = _local_entry(hass)
    result = await _start_reconfigure(hass, entry)
    rest_lookup = AsyncMock(return_value=456)
    with (
        patch(f"{CF}.connect", AsyncMock(return_value=_sock())),
        patch(f"{CF}._mdns_site_id_sync", return_value=456),
        patch(f"{CF}.get_device_site_id", rest_lookup),
    ):
        result = await hass.config_entries.flow.async_configure(
            # Leading/trailing junk and a trailing slash are normalised away.
            result["flow_id"], {CONF_HOST: f" {NEW_HOST}/ ", CONF_PASSWORD: "pw2"}
        )
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "reconfigure_successful"
        await hass.async_block_till_done()

    rest_lookup.assert_not_called()  # mDNS answered first
    updated = hass.config_entries.async_get_entry(entry.entry_id)
    assert updated.data[CONF_HOST] == NEW_HOST
    assert updated.data[CONF_PASSWORD] == "pw2"
    assert updated.data[CONF_SITE_ID] == 456
    assert updated.title == f"SolarAssistant ({NEW_HOST})"
    # unique_id is intentionally kept so entities/devices are not orphaned.
    assert updated.unique_id == f"local:{HOST}"


async def test_reconfigure_host_change_drops_stale_site_id(hass, mock_setup_entry):
    entry = _local_entry(hass)
    result = await _start_reconfigure(hass, entry)
    with (
        patch(f"{CF}.connect", AsyncMock(return_value=_sock())),
        patch(f"{CF}.get_device_site_id", AsyncMock(return_value=None)),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: NEW_HOST, CONF_PASSWORD: ""}
        )
        assert result["type"] is FlowResultType.ABORT
        await hass.async_block_till_done()

    updated = hass.config_entries.async_get_entry(entry.entry_id)
    assert CONF_SITE_ID not in updated.data


async def test_reconfigure_password_only_keeps_host_and_site_id(hass, mock_setup_entry):
    entry = _local_entry(hass)
    result = await _start_reconfigure(hass, entry)
    connect = AsyncMock(return_value=_sock())
    discover = AsyncMock(return_value=999)
    with (
        patch(f"{CF}.connect", connect),
        patch(f"{CF}.get_device_site_id", discover),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: HOST, CONF_PASSWORD: "new-pw"}
        )
        assert result["type"] is FlowResultType.ABORT
        await hass.async_block_till_done()

    updated = hass.config_entries.async_get_entry(entry.entry_id)
    assert updated.data[CONF_HOST] == HOST
    assert updated.data[CONF_PASSWORD] == "new-pw"
    assert updated.data[CONF_SITE_ID] == 123
    discover.assert_not_called()
    assert connect.await_args.args[0].password == "new-pw"


@pytest.mark.parametrize("password_input", [{}, {CONF_PASSWORD: ""}])
async def test_reconfigure_blank_password_keeps_stored_one(
    hass, mock_setup_entry, password_input
):
    entry = _local_entry(hass, password="original")
    result = await _start_reconfigure(hass, entry)
    connect = AsyncMock(return_value=_sock())
    with patch(f"{CF}.connect", connect):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: HOST, **password_input}
        )
        assert result["type"] is FlowResultType.ABORT
        await hass.async_block_till_done()

    updated = hass.config_entries.async_get_entry(entry.entry_id)
    assert updated.data[CONF_PASSWORD] == "original"
    assert connect.await_args.args[0].password == "original"


# -- reconfigure: error paths --


@pytest.mark.parametrize(
    ("message", "error"),
    [
        ("authentication failed (HTTP 401) — check your token", "invalid_auth"),
        ("authentication failed (HTTP 403) — check your token", "invalid_auth"),
        ("connection timed out — is the device reachable?", "cannot_connect"),
        # A host containing "401" must not be mistaken for an auth failure.
        ("proxy unreachable (sa401.local) — site may be offline", "cannot_connect"),
    ],
)
async def test_reconfigure_connect_errors(hass, message, error):
    entry = _local_entry(hass)
    result = await _start_reconfigure(hass, entry)
    with patch(f"{CF}.connect", AsyncMock(side_effect=ConnectError(message))):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: NEW_HOST, CONF_PASSWORD: "pw"}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}
    assert hass.config_entries.async_get_entry(entry.entry_id).data[CONF_HOST] == HOST


async def test_reconfigure_rejects_host_used_by_another_entry(hass):
    entry = _local_entry(hass)
    _local_entry(hass, host=NEW_HOST)
    result = await _start_reconfigure(hass, entry)
    connect = AsyncMock(return_value=_sock())
    with patch(f"{CF}.connect", connect):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: NEW_HOST, CONF_PASSWORD: ""}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "already_configured"}
    connect.assert_not_called()
    assert hass.config_entries.async_get_entry(entry.entry_id).data[CONF_HOST] == HOST
