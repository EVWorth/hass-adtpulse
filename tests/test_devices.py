"""Tests for linking ADT Pulse devices to the gateway."""

from unittest.mock import MagicMock, patch

from homeassistant.helpers import device_registry as dr
from pyadtpulse.alarm_panel import ADT_ALARM_OFF
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.adtpulse import utils
from custom_components.adtpulse.const import ADTPULSE_DOMAIN
from custom_components.adtpulse.alarm_control_panel import ADTPulseAlarm


def _site() -> MagicMock:
    site = MagicMock()
    site.id = "12345"
    site.alarm_control_panel.status = ADT_ALARM_OFF
    return site


def _entry(hass) -> MockConfigEntry:
    entry = MockConfigEntry(domain=ADTPULSE_DOMAIN)
    entry.add_to_hass(hass)
    return entry


def _gateway(hass, entry, site) -> dr.DeviceEntry:
    utils.async_register_gateway_device(hass, entry, site)
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    (gateway,) = [d for d in devices if utils.gateway_identifier(site) in d.identifiers]
    return gateway


def _alarm_device_info(hass, entry, site) -> dict:
    coordinator = MagicMock()
    coordinator.config_entry = entry
    coordinator.adtpulse.site = site
    entity = ADTPulseAlarm(coordinator, site)
    entity.hass = hass
    info = entity.device_info
    # Home Assistant 2026.12 deprecated dict() on a DeviceInfo
    if hasattr(info, "as_dict"):
        return info.as_dict()
    return dict(info)


async def test_alarm_links_to_gateway_by_device_id(hass):
    """The alarm panel points at the gateway with via_device_id, not via_device."""
    site, entry = _site(), _entry(hass)
    gateway = _gateway(hass, entry, site)
    info = _alarm_device_info(hass, entry, site)
    assert info["via_device_id"] == gateway.id
    assert "via_device" not in info


async def test_link_skipped_until_gateway_registered(hass):
    """Without a gateway device there's no link, rather than a bad one."""
    info = _alarm_device_info(hass, _entry(hass), _site())
    assert "via_device_id" not in info
    assert "via_device" not in info


async def test_older_home_assistant_uses_via_device(hass):
    """Before Home Assistant 2026.9, DeviceInfo only accepts via_device."""
    site, entry = _site(), _entry(hass)
    _gateway(hass, entry, site)
    with patch.object(utils, "VIA_DEVICE_ID_SUPPORTED", False):
        info = _alarm_device_info(hass, entry, site)
    assert info["via_device"] == (ADTPULSE_DOMAIN, "adt_pulse_gateway_12345")
    assert "via_device_id" not in info


async def test_registering_gateway_twice_keeps_one_device(hass):
    """Setup runs on every start; it must find the existing gateway device."""
    site, entry = _site(), _entry(hass)
    first = _gateway(hass, entry, site)
    second = _gateway(hass, entry, site)
    assert first.id == second.id
