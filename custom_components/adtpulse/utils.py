"""ADT Pulse utility functions."""

from typing import Any

from pyadtpulse.site import ADTPulseSite
from pyadtpulse.const import STATE_OK, STATE_ONLINE
from pyadtpulse.zones import ADTPulseZoneData
from homeassistant.core import HomeAssistant
from homeassistant.util import slugify
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry
from homeassistant.config_entries import ConfigEntry

from .const import ADTPULSE_DOMAIN

# pyadtpulse's state for a motion sensor that has just seen movement.
ZONE_STATE_MOTION = "Motion"
# pyadtpulse's state for a zone with a low battery. Pulse can report it in place
# of open or closed, and still give the zone's status as online.
ZONE_STATE_LOW_BATTERY = "LowBatt"
LOW_BATTERY = "Low Battery"


def migrate_entity_name(
    hass: HomeAssistant,
    site: ADTPulseSite,
    platform_name: str,
    entity_uid: str,
) -> None:
    """Migrate old entity names."""
    registry = entity_registry.async_get(hass)
    if registry is None:
        return
    # this seems backwards
    entity_id = registry.async_get_entity_id(
        domain=platform_name,
        platform=ADTPULSE_DOMAIN,
        unique_id=entity_uid,
    )
    if entity_id is not None:
        # change has_entity_name to True and set name to None for devices
        registry.async_update_entity(
            entity_id=entity_id,
            has_entity_name=True,
            name=None,
        )
        # rename site name to site id for entities which have site name
        slugified_site_name = slugify(site.name)
        if slugified_site_name in entity_id:
            registry.async_update_entity(
                entity_id=entity_id,
                new_entity_id=entity_id.replace(slugified_site_name, site.id),
            )


def get_gateway_unique_id(site: ADTPulseSite) -> str:
    """Get entity unique id for the gateway."""
    return f"adt_pulse_gateway_{site.id}"


# Home Assistant 2026.9 replaced DeviceInfo's via_device (an identifier) with
# via_device_id (a device registry ID), and deprecated via_device.
VIA_DEVICE_ID_SUPPORTED = "via_device_id" in dr.DeviceInfo.__annotations__


def gateway_identifier(site: ADTPulseSite) -> tuple[str, str]:
    """Return the device registry identifier of the site's gateway."""
    return (ADTPULSE_DOMAIN, get_gateway_unique_id(site))


def async_register_gateway_device(
    hass: HomeAssistant, entry: ConfigEntry, site: ADTPulseSite
) -> None:
    """Make sure the gateway device exists before devices that link to it.

    The alarm panel's platform is set up before the gateway's, and a device
    can only point at the gateway by ID once the gateway is registered. The
    gateway's own entity fills in the rest of its details.
    """
    dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={gateway_identifier(site)},
        name="ADT Pulse Gateway",
    )


def via_gateway(
    hass: HomeAssistant, entry: ConfigEntry | None, site: ADTPulseSite
) -> dict[str, Any]:
    """Return the DeviceInfo fields that link a device to the site's gateway.

    This is a plain dict because Home Assistant deprecated unpacking a
    DeviceInfo, and callers unpack this into their own.
    """
    identifier = gateway_identifier(site)
    # For HA <2026.9, link by the gateway's identifier.
    if not VIA_DEVICE_ID_SUPPORTED:
        return {"via_device": identifier}
    # Without a config entry the gateway device can't be found, so don't link
    if entry is None:
        return {}
    # Identifiers are only unique within a config entry, so search this one.
    for device in dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id):
        if identifier in device.identifiers:
            return {"via_device_id": device.id}
    # The gateway isn't registered yet so leave the device unlinked, not broken
    return {}


def get_alarm_unique_id(site: ADTPulseSite) -> str:
    """Get entity unique ID for alarm."""
    return f"adt_pulse_alarm_{site.id}"


def zone_is_open(zone: ADTPulseZoneData) -> bool:
    """Determine if a zone is opened.

    A low battery isn't an open zone: it's reported as trouble instead.
    """
    return zone.state not in (STATE_OK, ZONE_STATE_LOW_BATTERY)


def zone_trouble(zone: ADTPulseZoneData) -> str | None:
    """Return what is wrong with a zone, or None if it isn't in trouble."""
    if zone.status != STATE_ONLINE:
        return zone.status
    if zone.state == ZONE_STATE_LOW_BATTERY:
        return LOW_BATTERY
    return None


def zone_is_in_trouble(zone: ADTPulseZoneData) -> bool:
    """Determine if a zone is in trouble state."""
    return zone_trouble(zone) is not None


def zone_blocks_arming(zone: ADTPulseZoneData) -> bool:
    """Determine if a zone should stop a normal (not forced) arm.

    Active motion doesn't count: people move around while arming, and the
    panel only watches motion sensors once the exit delay is over.
    """
    if zone_is_in_trouble(zone):
        return True
    return zone_is_open(zone) and zone.state != ZONE_STATE_MOTION


def blocking_zones(site: ADTPulseSite) -> list[str]:
    """Return the zones that stop the system arming without force.

    Each entry is the zone name with its open state or trouble status, for
    example "Front Door open" or "Kitchen Window low battery".
    """
    zones = site.zones_as_dict
    if zones is None:
        return []
    return [
        f"{zone.name} {(zone_trouble(zone) or zone.state).lower()}"
        for zone in zones.values()
        if zone_blocks_arming(zone)
    ]


def system_can_be_armed(site: ADTPulseSite) -> bool:
    """Determine is the system is able to be armed without being forced."""
    zones = site.zones_as_dict
    if zones is None:
        return False
    return not any(zone_blocks_arming(zone) for zone in zones.values())
