"""Tests for the ADT Pulse alarm control panel."""

from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.util.dt import utcnow
from pyadtpulse.exceptions import PulseArmError, PulseOpenZonesError
from pyadtpulse.alarm_panel import (
    ADT_ALARM_OFF,
    ADT_ALARM_AWAY,
    ADT_ALARM_HOME,
    ADT_ALARM_ARMING,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.components.alarm_control_panel import AlarmControlPanelState
from pytest_homeassistant_custom_component.common import (
    async_capture_events,
    async_fire_time_changed,
)

from custom_components.adtpulse.alarm_control_panel import (
    ARM_ERROR_MESSAGE,
    ACTION_CONFIRM_TIMEOUT,
    ALARM_ACTION_FAILED_EVENT,
    ADTPulseAlarm,
)


def _alarm(
    zone_open: bool, zone_state: str | None = None, zone_status: str = "Online"
) -> tuple[ADTPulseAlarm, MagicMock]:
    """Return a disarmed alarm entity whose site has one zone."""
    site = MagicMock()
    site.id = "12345"
    site.alarm_control_panel.status = ADT_ALARM_OFF
    site.gateway.is_online = True
    if zone_state is None:
        zone_state = "Open" if zone_open else "OK"
    zone = MagicMock(state=zone_state, status=zone_status)
    site.zones_as_dict = {1: zone}
    site.zones = [zone]
    for name in ("async_arm_home", "async_arm_away", "async_arm_night"):
        setattr(site, name, AsyncMock(return_value=None))
    coordinator = MagicMock()
    coordinator.adtpulse.site = site
    coordinator.last_exception = None
    site.alarm_control_panel.alarm_text = None
    entity = ADTPulseAlarm(coordinator, site)
    entity.async_write_ha_state = MagicMock()
    return entity, site


@pytest.mark.parametrize(
    ("method", "site_call"),
    [
        ("async_alarm_arm_force_stay", "async_arm_home"),
        ("async_alarm_arm_custom_bypass", "async_arm_away"),
    ],
)
async def test_force_arm_with_open_zone(hass, method, site_call):
    """Force arming skips the open-zone check and arms with force_arm."""
    entity, site = _alarm(zone_open=True)
    _capture_failures(hass, entity)
    _capture_failures(hass, entity)
    await getattr(entity, method)()
    entity._stop_confirm()
    getattr(site, site_call).assert_awaited_once_with(force_arm=True)
    entity._stop_confirm()


async def test_normal_arm_with_open_zone_is_refused(hass):
    """A normal arm with an open zone is refused without calling ADT."""
    entity, site = _alarm(zone_open=True)
    _capture_failures(hass, entity)
    with pytest.raises(HomeAssistantError, match="opened/tripped zone"):
        await entity.async_alarm_arm_home()
    site.async_arm_home.assert_not_called()


@pytest.mark.parametrize("method", ["async_alarm_arm_home", "async_alarm_arm_away"])
async def test_motion_does_not_block_arming(hass, method):
    """A motion sensor reporting motion doesn't stop a normal arm (#24)."""
    entity, site = _alarm(zone_open=True, zone_state="Motion")
    _capture_failures(hass, entity)
    await getattr(entity, method)()
    entity._stop_confirm()
    getattr(site, method.replace("_alarm", "")).assert_awaited_once_with()


@pytest.mark.parametrize(
    ("zone_state", "zone_status"),
    [("Tamper", "Online"), ("Unknown", "Online"), ("Motion", "Low Battery")],
)
async def test_tamper_offline_or_trouble_still_blocks_arming(
    hass, zone_state, zone_status
):
    """Tampered, offline and troubled zones still refuse a normal arm."""
    entity, site = _alarm(
        zone_open=True, zone_state=zone_state, zone_status=zone_status
    )
    _capture_failures(hass, entity)
    with pytest.raises(HomeAssistantError, match="opened/tripped zone"):
        await entity.async_alarm_arm_home()
    site.async_arm_home.assert_not_called()


async def test_arm_home_when_closed(hass):
    """A normal arm with every zone closed arms home."""
    entity, site = _alarm(zone_open=False)
    _capture_failures(hass, entity)
    await entity.async_alarm_arm_home()
    site.async_arm_home.assert_awaited_once_with()
    entity._stop_confirm()


async def test_arm_that_raises_clears_assumed_state(hass):
    """An arm command that raises leaves the real state showing, not arming."""
    entity, site = _alarm(zone_open=False)
    site.async_arm_home.side_effect = RuntimeError("connection lost")
    events = _capture_failures(hass, entity)
    with pytest.raises(RuntimeError, match="connection lost"):
        await entity.async_alarm_arm_home()
    assert entity.alarm_state is AlarmControlPanelState.DISARMED
    await hass.async_block_till_done()
    assert len(events) == 1
    assert events[0].data["action"] == "armed_home"
    assert events[0].data["message"] == "connection lost"


async def test_disarm_that_raises_clears_assumed_state(hass):
    """A disarm command that raises leaves the real state showing, not disarming."""
    entity, site = _alarm(zone_open=False)
    site.alarm_control_panel.status = ADT_ALARM_AWAY
    site.async_disarm = AsyncMock(side_effect=RuntimeError("connection lost"))
    events = _capture_failures(hass, entity)
    with pytest.raises(RuntimeError, match="connection lost"):
        await entity.async_alarm_disarm()
    assert entity.alarm_state is AlarmControlPanelState.ARMED_AWAY
    await hass.async_block_till_done()
    assert len(events) == 1
    assert events[0].data["action"] == "disarmed"
    assert events[0].data["message"] == "connection lost"


async def test_unknown_status_update_does_not_raise():
    """An "unknown" alarm status updates as no state instead of raising."""
    entity, site = _alarm(zone_open=False)
    site.alarm_control_panel.status = "unknown"
    entity._handle_coordinator_update()
    assert entity.alarm_state is None
    entity.async_write_ha_state.assert_called_once()


def test_states_are_mapped():
    """The disarmed status maps to the disarmed state."""
    entity, _ = _alarm(zone_open=False)
    assert entity.alarm_state is AlarmControlPanelState.DISARMED


def _capture_failures(hass, entity: ADTPulseAlarm) -> list:
    """Attach entity to hass and return the failure events it fires."""
    entity.hass = hass
    entity.entity_id = "alarm_control_panel.adt"
    return async_capture_events(hass, ALARM_ACTION_FAILED_EVENT)


async def test_refused_arm_fires_failure_event(hass):
    """A refused arm fires an event naming the open zone."""
    entity, site = _alarm(zone_open=True)
    site.zones_as_dict[1].name = "Front Door"
    site.zones_as_dict[2] = MagicMock(state="Motion", status="Online")
    events = _capture_failures(hass, entity)
    with pytest.raises(HomeAssistantError):
        await entity.async_alarm_arm_away()
    await hass.async_block_till_done()
    assert len(events) == 1
    assert events[0].data == {
        "entity_id": "alarm_control_panel.adt",
        "action": "armed_away",
        "force": False,
        "message": ARM_ERROR_MESSAGE,
        "blocking_zones": ["Front Door open"],
    }


async def test_failed_command_fires_failure_event(hass):
    """An arm command ADT rejects fires an event with ADT's reason."""
    entity, site = _alarm(zone_open=False)
    site.async_arm_home.side_effect = PulseArmError("Panel is busy")
    events = _capture_failures(hass, entity)
    with pytest.raises(
        HomeAssistantError, match="Could not set alarm status to armed_home: Panel"
    ):
        await entity.async_alarm_arm_home()
    assert entity.alarm_state is AlarmControlPanelState.DISARMED
    await hass.async_block_till_done()
    assert len(events) == 1
    assert events[0].data["action"] == "armed_home"
    assert events[0].data["message"] == (
        "Could not set alarm status to armed_home: Panel is busy"
    )
    assert events[0].data["blocking_zones"] == []


async def test_pulse_open_zones_error_says_to_force_arm(hass):
    """Pulse finding open zones that HA thought closed suggests force arming."""
    entity, site = _alarm(zone_open=False)
    site.async_arm_away.side_effect = PulseOpenZonesError("Zones are open")
    events = _capture_failures(hass, entity)
    with pytest.raises(HomeAssistantError, match="opened/tripped zone"):
        await entity.async_alarm_arm_away()
    await hass.async_block_till_done()
    assert events[0].data["message"] == ARM_ERROR_MESSAGE


async def test_connection_error_fires_failure_event(hass):
    """An exception from pyadtpulse fires the event and still propagates."""
    entity, site = _alarm(zone_open=False)
    site.async_arm_home.side_effect = TimeoutError
    events = _capture_failures(hass, entity)
    with pytest.raises(TimeoutError):
        await entity.async_alarm_arm_home()
    await hass.async_block_till_done()
    assert events[0].data["message"] == "TimeoutError"


def _report(entity: ADTPulseAlarm, site: MagicMock, status: str) -> None:
    """Have Pulse report status for the alarm."""
    site.alarm_control_panel.status = status
    entity._handle_coordinator_update()


async def _time_passes(hass) -> None:
    """Move time past the confirmation timeout."""
    async_fire_time_changed(
        hass, utcnow() + timedelta(seconds=ACTION_CONFIRM_TIMEOUT + 1)
    )
    await hass.async_block_till_done()


async def test_successful_arm_fires_no_event(hass):
    """An arm that reaches the requested state fires no failure event."""
    entity, site = _alarm(zone_open=False)
    events = _capture_failures(hass, entity)
    await entity.async_alarm_arm_home()
    _report(entity, site, ADT_ALARM_HOME)
    await _time_passes(hass)
    assert events == []


async def test_accepted_command_never_carried_out_fires_event(hass):
    """A command Pulse accepts but the panel never carries out fires the event."""
    entity, site = _alarm(zone_open=True)
    events = _capture_failures(hass, entity)
    await entity.async_alarm_arm_force_stay()
    _report(entity, site, ADT_ALARM_ARMING)
    await hass.async_block_till_done()
    assert events == []
    await _time_passes(hass)
    assert len(events) == 1
    assert events[0].data["action"] == "armed_home"
    assert events[0].data["force"] is True
    assert "accepted the command" in events[0].data["message"]


async def test_disarm_after_arm_completes_is_not_a_failure(hass):
    """Disarming at the keypad after the arm completed fires no event."""
    entity, site = _alarm(zone_open=False)
    events = _capture_failures(hass, entity)
    await entity.async_alarm_arm_home()
    _report(entity, site, ADT_ALARM_HOME)
    _report(entity, site, ADT_ALARM_OFF)
    await _time_passes(hass)
    assert events == []


async def test_custom_bypass_is_confirmed_by_armed_away(hass):
    """Arm custom bypass arms away, so armed away confirms it."""
    entity, site = _alarm(zone_open=True)
    events = _capture_failures(hass, entity)
    await entity.async_alarm_arm_custom_bypass()
    site.alarm_control_panel.status = ADT_ALARM_AWAY
    await _time_passes(hass)
    assert events == []


async def test_new_action_replaces_pending_check(hass):
    """A second action cancels the first action's check."""
    entity, site = _alarm(zone_open=False)
    events = _capture_failures(hass, entity)
    site.async_disarm = AsyncMock(return_value=None)
    await entity.async_alarm_arm_home()
    _report(entity, site, ADT_ALARM_ARMING)
    await entity.async_alarm_disarm()
    _report(entity, site, ADT_ALARM_OFF)
    await _time_passes(hass)
    assert events == []


@pytest.mark.parametrize(
    ("status", "alarm_type"),
    [(ADT_ALARM_AWAY, "BURGLARY ALARM"), (ADT_ALARM_OFF, "Uncleared Alarm")],
)
def test_alarm_is_triggered_until_cleared(status, alarm_type):
    """An alarm shows as triggered while it sounds, and until it is cleared."""
    entity, site = _alarm(zone_open=False)
    site.alarm_control_panel.status = status
    site.alarm_control_panel.last_update = 0
    site.alarm_control_panel.alarm_text = alarm_type
    assert entity.alarm_state is AlarmControlPanelState.TRIGGERED
    assert entity.extra_state_attributes["alarm_type"] == alarm_type
    site.alarm_control_panel.alarm_text = None
    assert entity.alarm_state is not AlarmControlPanelState.TRIGGERED


async def test_uncleared_alarm_can_be_cleared(hass):
    """Disarming an already disarmed panel is sent to ADT if it has an alarm."""
    entity, site = _alarm(zone_open=False)
    site.alarm_control_panel.alarm_text = "Uncleared Alarm"
    _capture_failures(hass, entity)
    site.async_disarm = AsyncMock(return_value=None)
    await entity.async_alarm_disarm()
    entity._stop_confirm()
    site.async_disarm.assert_awaited_once_with()


async def test_uncleared_alarm_explains_why_arming_is_refused(hass):
    """Arming with an uncleared alarm says how to clear it."""
    entity, site = _alarm(zone_open=False)
    site.alarm_control_panel.alarm_text = "Uncleared Alarm"
    _capture_failures(hass, entity)
    with pytest.raises(HomeAssistantError, match="shows Uncleared Alarm; disarm it"):
        await entity.async_alarm_arm_away()
    site.async_arm_away.assert_not_called()


async def test_alarm_left_uncleared_after_disarm_is_reported(hass):
    """Disarming that leaves the alarm uncleared says to disarm again."""
    entity, site = _alarm(zone_open=False)
    site.alarm_control_panel.status = ADT_ALARM_AWAY
    site.alarm_control_panel.alarm_text = "BURGLARY ALARM"
    site.async_disarm = AsyncMock(return_value=None)
    events = _capture_failures(hass, entity)
    await entity.async_alarm_disarm()
    site.alarm_control_panel.alarm_text = "Uncleared Alarm"
    _report(entity, site, ADT_ALARM_OFF)
    await _time_passes(hass)
    assert len(events) == 1
    assert "disarm it again to clear it" in events[0].data["message"]


async def test_arming_to_the_current_mode_is_ignored(hass):
    """Asking for the mode the alarm is already in isn't a failure."""
    entity, site = _alarm(zone_open=False)
    site.alarm_control_panel.status = ADT_ALARM_AWAY
    events = _capture_failures(hass, entity)
    await entity.async_alarm_arm_away()
    await hass.async_block_till_done()
    site.async_arm_away.assert_not_called()
    assert events == []


@pytest.mark.parametrize("gateway_online", [True, False])
async def test_arming_to_a_mode_that_may_be_out_of_date_fails(hass, gateway_online):
    """Without a good connection, the mode last seen may no longer be right."""
    entity, site = _alarm(zone_open=False)
    site.alarm_control_panel.status = ADT_ALARM_AWAY
    site.gateway.is_online = gateway_online
    if gateway_online:
        entity.coordinator.last_exception = RuntimeError("no connection")
    events = _capture_failures(hass, entity)
    with pytest.raises(HomeAssistantError, match="may be out of date"):
        await entity.async_alarm_arm_away()
    await hass.async_block_till_done()
    site.async_arm_away.assert_not_called()
    assert len(events) == 1
