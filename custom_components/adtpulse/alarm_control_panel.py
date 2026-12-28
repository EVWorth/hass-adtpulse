"""Support for ADT Pulse alarm control panels."""

import logging
from typing import Any
from datetime import datetime
from functools import partial
from collections.abc import Callable, Coroutine

from pyadtpulse.site import ADTPulseSite
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.util.dt import as_local
from pyadtpulse.exceptions import PulseArmError, PulseOpenZonesError
from pyadtpulse.alarm_panel import (
    ADT_ALARM_OFF,
    ADT_ALARM_AWAY,
    ADT_ALARM_HOME,
    ADT_ALARM_NIGHT,
    ADT_ALARM_ARMING,
    ADT_ALARM_DISARMING,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_call_later
from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import (
    AddEntitiesCallback,
    async_get_current_platform,
)
from homeassistant.components.alarm_control_panel import (
    AlarmControlPanelState,
    AlarmControlPanelEntity,
    AlarmControlPanelEntityFeature,
)

from .const import ADTPULSE_DOMAIN
from .utils import (
    via_gateway,
    blocking_zones,
    get_alarm_unique_id,
    migrate_entity_name,
    system_can_be_armed,
)
from .base_entity import ADTPulseEntity
from .coordinator import ALARM_CONTEXT, ADTPulseDataUpdateCoordinator

logger = logging.getLogger(__name__)

ALARM_MAP = {
    ADT_ALARM_ARMING: AlarmControlPanelState.ARMING,
    ADT_ALARM_AWAY: AlarmControlPanelState.ARMED_AWAY,
    ADT_ALARM_DISARMING: AlarmControlPanelState.DISARMING,
    ADT_ALARM_HOME: AlarmControlPanelState.ARMED_HOME,
    ADT_ALARM_OFF: AlarmControlPanelState.DISARMED,
    ADT_ALARM_NIGHT: AlarmControlPanelState.ARMED_NIGHT,
}


FORCE_ARM = "force arm"
ALARM_ACTION_FAILED_EVENT = f"{ADTPULSE_DOMAIN}_alarm_action_failed"
# How long Pulse gets to report the requested state after accepting a command.
# Arming waits out the panel's exit delay first.
ACTION_CONFIRM_TIMEOUT = 300
# The state each action should end in, where that isn't the action itself.
ACTION_RESULT_STATE = {
    AlarmControlPanelState.ARMED_CUSTOM_BYPASS: AlarmControlPanelState.ARMED_AWAY,
}
ARM_ERROR_MESSAGE = (
    f"Pulse system cannot be armed due to opened/tripped zone - use {FORCE_ARM}"
)


async def async_setup_entry(
    hass: HomeAssistant,
    config: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up an alarm control panel for ADT Pulse."""
    coordinator: ADTPulseDataUpdateCoordinator = hass.data[ADTPULSE_DOMAIN][
        config.entry_id
    ]
    if not coordinator:
        logger.error("ADT Pulse service not initialized, cannot setup alarm platform")
        return
    site = coordinator.adtpulse.site
    migrate_entity_name(
        hass,
        site,
        "alarm_control_panel",
        get_alarm_unique_id(site),
    )
    alarm_devices = [ADTPulseAlarm(coordinator, site)]

    async_add_entities(alarm_devices)
    platform = async_get_current_platform()
    platform.async_register_entity_service(
        "force_stay", {}, "async_alarm_arm_force_stay"
    )
    platform.async_register_entity_service(
        "force_away", {}, "async_alarm_arm_custom_bypass"
    )


class ADTPulseAlarm(ADTPulseEntity, AlarmControlPanelEntity):
    """An alarm_control_panel implementation for ADT Pulse."""

    def __init__(
        self,
        coordinator: ADTPulseDataUpdateCoordinator,
        site: ADTPulseSite,
    ):
        """Initialize the alarm control panel."""
        logger.debug("%s: adding alarm control panel for %s", ADTPULSE_DOMAIN, site.id)
        self._name = f"ADT Alarm Panel - Site {site.id}"
        self._assumed_state: AlarmControlPanelState | None = None
        self._cancel_confirm: CALLBACK_TYPE | None = None
        self._confirm_state: AlarmControlPanelState | None = None
        super().__init__(coordinator, ALARM_CONTEXT)

    @property
    def alarm_state(self) -> AlarmControlPanelState | None:
        """Return the current alarm state."""
        if self._assumed_state is not None:
            return self._assumed_state
        return self._reported_state

    @property
    def _reported_state(self) -> AlarmControlPanelState | None:
        """Return the state Pulse reports, ignoring any assumed state.

        An alarm that is over but not cleared still counts as triggered, as it
        does on the panel, until it is disarmed again.
        """
        if self.coordinator.alarm_type is not None:
            return AlarmControlPanelState.TRIGGERED
        return ALARM_MAP.get(self._alarm.status)

    @property
    def assumed_state(self) -> bool:
        """Return if the alarm is in an assumed state."""
        return self._assumed_state is not None

    @property
    def supported_features(self) -> AlarmControlPanelEntityFeature:
        """Return the list of supported features."""
        return (
            AlarmControlPanelEntityFeature.ARM_AWAY
            | AlarmControlPanelEntityFeature.ARM_CUSTOM_BYPASS
            | AlarmControlPanelEntityFeature.ARM_HOME
            | AlarmControlPanelEntityFeature.ARM_NIGHT
        )

    @property
    def device_info(self) -> DeviceInfo:
        """Return device info.

        We set the identifiers to the site id since it is unique across all sites
        and the zones can be identified by site id and zone name
        """
        return DeviceInfo(
            identifiers={(ADTPULSE_DOMAIN, self._site.id)},
            manufacturer=self._alarm.manufacturer,
            model=self._alarm.model,
            **via_gateway(self.hass, self.coordinator.config_entry, self._site),
            name=self._name,
        )

    async def _perform_alarm_action(
        self,
        arm_disarm_func: Callable[[], Coroutine[Any, Any, None]],
        action: AlarmControlPanelState,
        force: bool = False,
    ) -> None:
        """Run an arm or disarm action, firing an event if it fails.

        Home Assistant shows the error to whoever called the action, but
        callers such as HomeKit can't display it, so the failure is also fired
        as ALARM_ACTION_FAILED_EVENT for automations to report.

        Pulse can accept a command that the panel never carries out, so once a
        command is accepted, the event also fires if the alarm hasn't reached
        the requested state ACTION_CONFIRM_TIMEOUT seconds later.
        """
        self._stop_confirm()
        try:
            sent = await self._run_alarm_action(arm_disarm_func, action, force)
        except Exception as err:
            self._fire_action_failed(action, force, str(err) or type(err).__name__)
            raise
        if sent:
            self._confirm_state = ACTION_RESULT_STATE.get(action, action)
            self._cancel_confirm = async_call_later(
                self.hass,
                ACTION_CONFIRM_TIMEOUT,
                partial(self._confirm_action, action, force),
            )

    def _fire_action_failed(
        self, action: AlarmControlPanelState, force: bool, message: str
    ) -> None:
        """Fire ALARM_ACTION_FAILED_EVENT for a failed action."""
        self.hass.bus.async_fire(
            ALARM_ACTION_FAILED_EVENT,
            {
                "entity_id": self.entity_id,
                "action": str(action),
                "force": force,
                "message": message,
                "blocking_zones": blocking_zones(self._site),
            },
        )

    @callback
    def _confirm_action(
        self, action: AlarmControlPanelState, force: bool, _now: datetime
    ) -> None:
        """Fire the failure event if the alarm didn't reach the action's state."""
        expected = self._confirm_state
        self._cancel_confirm = None
        self._confirm_state = None
        actual = self._reported_state
        if actual == expected:
            return
        logger.warning(
            "ADT Pulse alarm is %s %d seconds after the command to set it to %s",
            actual,
            ACTION_CONFIRM_TIMEOUT,
            expected,
        )
        if (
            action == AlarmControlPanelState.DISARMED
            and self._alarm.status == ADT_ALARM_OFF
        ):
            message = (
                f"The alarm is disarmed but still shows {self.coordinator.alarm_type}; "
                "disarm it again to clear it"
            )
        else:
            message = (
                f"Pulse accepted the command, but the alarm is {actual} "
                f"{ACTION_CONFIRM_TIMEOUT} seconds later instead of {expected}"
            )
        self._fire_action_failed(action, force, message)

    @callback
    def _stop_confirm(self) -> None:
        """Cancel a pending check from an earlier action."""
        if self._cancel_confirm is not None:
            self._cancel_confirm()
            self._cancel_confirm = None
        self._confirm_state = None

    async def async_will_remove_from_hass(self) -> None:
        """Cancel a pending check when the entity is removed."""
        self._stop_confirm()
        await super().async_will_remove_from_hass()

    async def _run_alarm_action(
        self,
        arm_disarm_func: Callable[[], Coroutine[Any, Any, None]],
        action: AlarmControlPanelState,
        force: bool,
    ) -> bool:
        """Check the alarm can change to action, then call arm_disarm_func.

        arm_disarm_func is only called (and its coroutine only created) once the
        checks pass. force skips the open-zone check, for force arming.

        Returns:
            True if Pulse accepted the command, False if the alarm was already
            in that state and no command was sent.

        Raises:
            HomeAssistantError: the alarm can't change to action, or Pulse
                refused the command.
        """
        logger.debug("%s: Setting Alarm to %s", ADTPULSE_DOMAIN, action)
        # A request for the mode the alarm is already in is ignored, not
        # failed. This check must come before _check_if_system_armable, which
        # refuses to arm an armed alarm. Otherwise, arming away while
        # already armed away raised and fired adtpulse_alarm_action_failed.
        # ACTION_RESULT_STATE maps an action to the state it ends in, since
        # Pulse reports a custom bypass arm as armed away.
        if self.alarm_state == ACTION_RESULT_STATE.get(action, action):
            # While Pulse or the gateway is offline, the mode last seen may be
            # out of date, so the alarm may not really be armed. Fail an arm
            # request rather than ignore it. A disarm is still ignored.
            # The panel is always available, so ask what the other entities use
            if action != AlarmControlPanelState.DISARMED and not super().available:
                raise HomeAssistantError(
                    f"Cannot set alarm to {action}: it last showed as "
                    f"{self.alarm_state}, but Pulse or its gateway is offline, "
                    "so that may be out of date"
                )
            logger.warning("Attempting to set alarm to same state, ignoring")
            return False
        # Only a real change of mode gets here, so a refusal now is a real
        # failure such as armed in another mode or zones open without force.
        if action != AlarmControlPanelState.DISARMED:
            self._check_if_system_armable(action, force)
        if not self._gateway.is_online:
            self._assumed_state = action
        elif action == AlarmControlPanelState.DISARMED:
            self._assumed_state = AlarmControlPanelState.DISARMING
        else:
            self._assumed_state = AlarmControlPanelState.ARMING
        self.async_write_ha_state()
        try:
            await arm_disarm_func()
        except PulseOpenZonesError as err:
            logger.warning("Pulse won't set alarm to %s: zones are open", action)
            raise HomeAssistantError(ARM_ERROR_MESSAGE) from err
        except PulseArmError as err:
            logger.warning("Pulse refused to set alarm to %s: %s", action, err)
            raise HomeAssistantError(
                f"Could not set alarm status to {action}: {err}"
            ) from err
        finally:
            # Clear the assumed state however the call ends, so an exception
            # doesn't leave the entity stuck at arming/disarming.
            self._assumed_state = None
            self.async_write_ha_state()
        return True

    async def async_alarm_disarm(self, code: str | None = None) -> None:
        """Send disarm command."""
        await self._perform_alarm_action(
            arm_disarm_func=self._site.async_disarm,
            action=AlarmControlPanelState.DISARMED,
        )

    def _check_if_system_armable(self, new_state: str, force: bool) -> None:
        """Checks if we can arm the system, raises exceptions if not."""
        if self.alarm_state == AlarmControlPanelState.TRIGGERED:
            raise HomeAssistantError(
                f"Cannot set alarm to {new_state} because it shows "
                f"{self.coordinator.alarm_type}; disarm it to clear that first"
            )
        if self.alarm_state != AlarmControlPanelState.DISARMED:
            raise HomeAssistantError(
                f"Cannot set alarm to {new_state} "
                f"because currently set to {self.alarm_state}"
            )
        if not force and not system_can_be_armed(self._site):
            raise HomeAssistantError(ARM_ERROR_MESSAGE)

    async def async_alarm_arm_home(self, code: str | None = None) -> None:
        """Send arm home command."""
        await self._perform_alarm_action(
            arm_disarm_func=self._site.async_arm_home,
            action=AlarmControlPanelState.ARMED_HOME,
        )

    async def async_alarm_arm_away(self, code: str | None = None) -> None:
        """Send arm away command."""
        await self._perform_alarm_action(
            arm_disarm_func=self._site.async_arm_away,
            action=AlarmControlPanelState.ARMED_AWAY,
        )

    # Pulse can arm away or home with bypass
    async def async_alarm_arm_custom_bypass(self, code: str | None = None) -> None:
        """Send force arm command."""
        await self._perform_alarm_action(
            arm_disarm_func=partial(self._site.async_arm_away, force_arm=True),
            action=AlarmControlPanelState.ARMED_CUSTOM_BYPASS,
            force=True,
        )

    async def async_alarm_arm_night(self, code: str | None = None) -> None:
        """Send arm night command."""
        await self._perform_alarm_action(
            arm_disarm_func=self._site.async_arm_night,
            action=AlarmControlPanelState.ARMED_NIGHT,
        )

    async def async_alarm_arm_force_stay(self) -> None:
        """Send force arm stay command.

        This type of arming isn't implemented in HA, but we put it in anyway for
        use as a service call.
        """
        await self._perform_alarm_action(
            arm_disarm_func=partial(self._site.async_arm_home, force_arm=True),
            action=AlarmControlPanelState.ARMED_HOME,
            force=True,
        )

    @property
    def extra_state_attributes(self) -> dict:
        """Return the state attributes."""
        return {
            "last_update_time": as_local(
                datetime.fromtimestamp(self._alarm.last_update)
            ),
            "alarm_state": self._alarm.status,
            "alarm_type": self.coordinator.alarm_type,
        }

    @property
    def unique_id(self) -> str:
        """Return HA unique id.

        Returns:
            str: the unique id
        """
        return get_alarm_unique_id(self._site)

    @property
    def code_format(self) -> None:
        """Return code format.

        Returns:
            None (not implmented)
        """
        return None

    @property
    def available(self) -> bool:
        """Alarm panel is always available even if gateway isn't."""
        return True

    @property
    def code_arm_required(self) -> bool:
        """Whether the code is required for arm actions."""
        return False

    @callback
    def _handle_coordinator_update(self) -> None:
        logger.debug(
            "Updating Pulse alarm to %s for site %s",
            self._site.alarm_control_panel.status,
            self._site.id,
        )
        # the alarm got there, so a later change (such as a keypad disarm)
        # isn't a failure of the command
        if (
            self._confirm_state is not None
            and self._reported_state == self._confirm_state
        ):
            self._stop_confirm()
        self.async_write_ha_state()
