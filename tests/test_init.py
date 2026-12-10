"""Tests for setting up an ADT Pulse entry."""

import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from pyadtpulse.const import DEFAULT_API_HOST
from homeassistant.const import (
    CONF_PASSWORD,
    CONF_USERNAME,
    EVENT_HOMEASSISTANT_STOP,
)
from pyadtpulse.exceptions import (
    PulseMFARequiredError,
    PulseNotLoggedInError,
    PulseClientConnectionError,
    PulseServerConnectionError,
)
from pyadtpulse.pulse_backoff import PulseBackoff
from homeassistant.config_entries import ConfigEntryState
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.adtpulse.const import (
    CONF_HOSTNAME,
    ADTPULSE_DOMAIN,
    CONF_FINGERPRINT,
)

from .conftest import make_pulse


def _entry(hass) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=ADTPULSE_DOMAIN,
        data={
            CONF_USERNAME: "user@example.com",
            CONF_PASSWORD: "test-password",
            CONF_HOSTNAME: DEFAULT_API_HOST,
            CONF_FINGERPRINT: "fingerprint",
        },
    )
    entry.add_to_hass(hass)
    return entry


@pytest.mark.parametrize(
    "error",
    [
        PulseServerConnectionError("DNS failure", PulseBackoff("test", 1)),
        PulseClientConnectionError("network down", PulseBackoff("test", 1)),
        # Pulse turned the login away without rejecting the credentials (#29)
        PulseNotLoggedInError(),
    ],
)
async def test_network_error_retries_setup(hass, error):
    """A network error, or a login Pulse turned away, retries setup."""
    pulse = make_pulse()
    pulse.async_login.side_effect = error
    entry = _entry(hass)
    with patch("custom_components.adtpulse.PyADTPulseAsync", return_value=pulse):
        await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_mfa_at_startup_starts_reauth(hass):
    """An entry that hits MFA at startup asks the user to re-authenticate."""
    pulse = make_pulse()
    pulse.async_login.side_effect = PulseMFARequiredError()
    entry = _entry(hass)
    with patch("custom_components.adtpulse.PyADTPulseAsync", return_value=pulse):
        await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert [f["context"]["source"] for f in flows] == ["reauth"]


async def _setup_loaded_entry(hass):
    """Set up an entry whose login works, without loading its platforms."""
    pulse = make_pulse()
    # the coordinator waits here for updates until it's stopped
    pulse.async_wait_for_update = AsyncMock(side_effect=asyncio.Event().wait)
    entry = _entry(hass)
    with (
        patch("custom_components.adtpulse.PyADTPulseAsync", return_value=pulse),
        patch.object(hass.config_entries, "async_forward_entry_setups", AsyncMock()),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.LOADED
    return entry, pulse


async def test_logout_when_home_assistant_stops(hass):
    """Stopping Home Assistant ends the Pulse session (#29).

    Home Assistant doesn't unload entries when it stops, and a session left
    open at ADT turns away the login after the restart.
    """
    _, pulse = await _setup_loaded_entry(hass)
    pulse.async_logout.assert_not_awaited()
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    pulse.async_logout.assert_awaited_once()


async def test_logout_failure_on_stop_is_logged(hass, caplog):
    """A logout that fails on shutdown is logged and doesn't raise."""
    _, pulse = await _setup_loaded_entry(hass)
    pulse.async_logout.side_effect = RuntimeError("portal down")
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    assert "Could not log out of ADT Pulse on shutdown" in caplog.text
