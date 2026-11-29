"""ADT Pulse utility functions."""

from pyadtpulse.site import ADTPulseSite
from pyadtpulse.const import STATE_OK, STATE_ONLINE
from pyadtpulse.zones import ADTPulseZoneData
from homeassistant.core import HomeAssistant
from homeassistant.util import slugify
from homeassistant.helpers import entity_registry

from .const import ADTPULSE_DOMAIN

# pyadtpulse's state for a motion sensor that has just seen movement.
ZONE_STATE_MOTION = "Motion"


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


def get_alarm_unique_id(site: ADTPulseSite) -> str:
    """Get entity unique ID for alarm."""
    return f"adt_pulse_alarm_{site.id}"


def zone_is_open(zone: ADTPulseZoneData) -> bool:
    """Determine if a zone is opened."""
    return zone.state != STATE_OK


def zone_is_in_trouble(zone: ADTPulseZoneData) -> bool:
    """Determine if a zone is in trouble state."""
    return zone.status != STATE_ONLINE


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
        f"{zone.name} "
        f"{(zone.status if zone_is_in_trouble(zone) else zone.state).lower()}"
        for zone in zones.values()
        if zone_blocks_arming(zone)
    ]


def system_can_be_armed(site: ADTPulseSite) -> bool:
    """Determine is the system is able to be armed without being forced."""
    zones = site.zones_as_dict
    if zones is None:
        return False
    return not any(zone_blocks_arming(zone) for zone in zones.values())
