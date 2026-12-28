"""ADT Pulse Update Coordinator."""

import logging
from typing import Any
from asyncio import Task, CancelledError
from collections.abc import Callable

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.util.dt import utcnow, as_local, utc_from_timestamp
from pyadtpulse.exceptions import (
    PulseConnectionError,
    PulseMFARequiredError,
    PulseNotLoggedInError,
    PulseExceptionWithRetry,
    PulseAuthenticationError,
    PulseExceptionWithBackoff,
)
from homeassistant.exceptions import ConfigEntryNotReady
from pyadtpulse.pulse_backoff import PulseBackoff
from pyadtpulse.pyadtpulse_async import PulseUpdate
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import ADTPULSE_DOMAIN
from .pulse_client import ADTPulseClient

logger = logging.getLogger(__name__)

ALARM_CONTEXT = "Alarm"
ZONE_CONTEXT_PREFIX = "Zone "
ZONE_TROUBLE_PREFIX = " Trouble"
CONNECTION_STATUS_CONTEXT = "ConnectionStatus"
NEXT_REFRESH_CONTEXT = "NextRefresh"

# seconds to wait before the second attempt to log back in; it doubles after
# each failure, up to pyadtpulse's maximum backoff
RELOGIN_BACKOFF_INITIAL = 10.0


class ADTPulseDataUpdateCoordinator(DataUpdateCoordinator):
    """Update Coordinator for ADT Pulse entities."""

    def __init__(self, hass: HomeAssistant, pulse_service: ADTPulseClient):
        """Initialize Pulse data update coordinator.

        Args:
            hass (HomeAssistant): hass object
            pulse_service (ADTPulseClient): ADT Pulse API service object used to
                fetch updates and manage session state.
        """
        logger.debug("%s: creating update coordinator", ADTPULSE_DOMAIN)
        self._adt_pulse = pulse_service
        self._update_task: Task | None = None
        self._relogin_backoff = PulseBackoff(
            "Coordinator relogin", RELOGIN_BACKOFF_INITIAL
        )
        super().__init__(
            hass,
            logger,
            name=ADTPULSE_DOMAIN,
        )
        self._listener_dictionary: dict[str, CALLBACK_TYPE] = {}
        # the alarm the entities were last told about
        self._reported_alarm_type: str | None = None

    @property
    def adtpulse(self) -> ADTPulseClient:
        """Return the ADT Pulse service object."""
        return self._adt_pulse

    @property
    def alarm_type(self) -> str | None:
        """Return the alarm Pulse shows, such as "BURGLARY ALARM", or None."""
        return self._adt_pulse.alarm_type

    @callback
    def async_add_listener(
        self, update_callback: CALLBACK_TYPE, context: Any = None
    ) -> Callable[[], None]:
        """Listen for data updates."""
        self._listener_dictionary[context] = update_callback
        return super().async_add_listener(update_callback, context)

    @callback
    def async_update_listeners(self) -> None:
        """Update listeners based update returned data."""
        start_time = utcnow()
        # an alarm going off doesn't change the armed status, so it isn't part
        # of alarm_changed
        alarm_type_changed = self.alarm_type != self._reported_alarm_type
        self._reported_alarm_type = self.alarm_type
        if not self.data:
            self._call_all_listeners()
            logger.debug(
                "%s: async_update_listeners took %s",
                ADTPULSE_DOMAIN,
                utcnow() - start_time,
            )
            return
        data_to_update: PulseUpdate = self.data
        if data_to_update.alarm_changed or alarm_type_changed:
            self._call_listener(ALARM_CONTEXT)
        for zone in data_to_update.updated_zones:
            self._call_listener(ZONE_CONTEXT_PREFIX + str(zone))
            self._call_listener(ZONE_CONTEXT_PREFIX + str(zone) + ZONE_TROUBLE_PREFIX)
        for i in CONNECTION_STATUS_CONTEXT, NEXT_REFRESH_CONTEXT:
            self._call_listener(i)
        logger.debug(
            "%s: partial async_update_listeners took %s",
            ADTPULSE_DOMAIN,
            utcnow() - start_time,
        )

    def _call_all_listeners(self) -> None:
        """Call every entity's listener.

        Used instead of the parent's async_update_listeners(), which lets a
        listener's error through on Home Assistant before 2026.5.
        """
        for context in list(self._listener_dictionary):
            self._call_listener(context)

    def _call_listener(self, context: str) -> None:
        """Call one entity's listener.

        A listener that fails is logged and skipped, so one entity can't stop
        the others, or the update loop, from getting updates.
        """
        update_callback = self._listener_dictionary.get(context)
        if update_callback is None:
            logger.debug("%s: no listener for %s", ADTPULSE_DOMAIN, context)
            return
        try:
            update_callback()
        except Exception:
            logger.exception(
                "%s: error updating listener for %s", ADTPULSE_DOMAIN, context
            )

    async def start(self) -> None:
        """Start ADT Pulse update coordinator.

        This doesn't really need to be async, but it is to yield the event loop.
        """
        if not self._update_task:
            ce = self.config_entry
            if ce:
                self._update_task = ce.async_create_background_task(
                    self.hass, self._async_update_data(), "ADT Pulse Data Update"
                )
            else:
                raise ConfigEntryNotReady

    async def stop(self):
        """Stop ADT Pulse update coordinator."""
        if self._update_task:
            if not self._update_task.cancelled():
                self._update_task.cancel()
            await self._update_task
            self._update_task = None

    async def _async_update_data(self) -> None:
        """Fetch data from ADT Pulse."""
        while not self._shutdown_requested and not self.hass.is_stopping:
            data = None
            logger.debug("%s: coordinator waiting for updates", ADTPULSE_DOMAIN)
            update_exception: Exception | None = None
            try:
                data = await self._adt_pulse.async_wait_for_update()
            except (PulseAuthenticationError, PulseMFARequiredError) as ex:
                update_exception = ex
                self._start_reauth(ex)
                return
            except PulseNotLoggedInError as ex:
                # Pulse ended the session, or pyadtpulse stopped its update
                # tasks. That isn't a credentials problem, so log back in
                # below instead of asking the user to re-authenticate.
                logger.info(
                    "%s: ADT Pulse session ended, logging back in", ADTPULSE_DOMAIN
                )
                update_exception = ex
            except PulseExceptionWithRetry as ex:
                if ex.retry_time:
                    logger.debug(
                        "%s: coordinator received retryable exception will retry at %s",
                        ADTPULSE_DOMAIN,
                        as_local(utc_from_timestamp(ex.retry_time)),
                    )
                update_exception = ex
            except PulseExceptionWithBackoff as ex:
                update_exception = ex
                logger.debug(
                    "%s: coordinator received backoff exception, backing off for %s seconds",  # noqa: E501
                    ADTPULSE_DOMAIN,
                    ex.backoff.get_current_backoff_interval(),
                )
            except PulseConnectionError as ex:
                # Such as PulseResponseError for an unusable page. pyadtpulse
                # keeps polling, so keep waiting for the next update.
                logger.debug("%s: coordinator received %s", ADTPULSE_DOMAIN, ex)
                update_exception = ex
            except CancelledError:
                logger.debug("%s: coordinator received cancellation", ADTPULSE_DOMAIN)
                return
            except Exception as ex:
                logger.error(
                    "%s: coordinator received unknown exception %s, exiting...",
                    ADTPULSE_DOMAIN,
                    ex,
                )
                raise
            finally:
                self._publish_update(data, update_exception)

            if isinstance(update_exception, PulseNotLoggedInError):
                if not await self._async_relogin():
                    return
                continue

            logger.debug(
                "%s: coordinator received update notification", ADTPULSE_DOMAIN
            )

    def _publish_update(
        self, data: PulseUpdate | None, update_exception: Exception | None
    ) -> None:
        """Pass an update, or the error that replaced it, to the entities."""
        if update_exception:
            self.async_set_update_error(update_exception)
            # async_set_update_error will only notify listeners on first error
            # it also doesn't reset data
            self.data = None
            if not self.last_update_success:
                self.async_update_listeners()
        else:
            recovered = self.last_exception is not None
            self.last_exception = None
            self.async_set_updated_data(data)
            if recovered:
                # The error made every entity unavailable, and the update only
                # reaches those it names, so tell the rest that it's over.
                self._call_all_listeners()

    def _start_reauth(self, ex: Exception) -> None:
        """Ask the user to re-authenticate after Pulse rejected the login."""
        logger.error(
            "%s: ADT Pulse needs you to sign in again: %s", ADTPULSE_DOMAIN, ex
        )
        if self.config_entry:
            self.config_entry.async_start_reauth(self.hass)

    async def _async_relogin(self) -> bool:
        """Log back in after the Pulse session ended.

        Waits longer after each failed attempt, so a portal outage doesn't
        get hammered with logins.

        Returns:
            bool: False if Pulse rejected the credentials or asked for a
                verification code, so reauthentication was started, or if
                the coordinator was stopped; the update loop should then end.
                True otherwise, whether or not the login worked; if it
                didn't, the loop tries again.
        """
        try:
            await self._relogin_backoff.async_wait_for_backoff()
            await self._adt_pulse.async_login()
        except CancelledError:
            logger.debug("%s: coordinator received cancellation", ADTPULSE_DOMAIN)
            return False
        except (PulseAuthenticationError, PulseMFARequiredError) as ex:
            self._start_reauth(ex)
            return False
        except (
            PulseNotLoggedInError,
            PulseConnectionError,
            PulseExceptionWithBackoff,
        ) as ex:
            # PulseExceptionWithBackoff includes PulseAccountLockedError, which
            # clears by itself once its retry time passes
            logger.warning(
                "%s: could not log back in to ADT Pulse, will retry: %s",
                ADTPULSE_DOMAIN,
                ex,
            )
            self._relogin_backoff.increment_backoff()
            if isinstance(ex, PulseExceptionWithRetry):
                try:
                    await ex.backoff.async_wait_for_backoff()
                except CancelledError:
                    return False
            return True
        self._relogin_backoff.reset_backoff()
        logger.info("%s: logged back in to ADT Pulse", ADTPULSE_DOMAIN)
        return True
