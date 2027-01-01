"""Tests for the ADT Pulse sensors."""

from unittest.mock import MagicMock

import pytest
from pyadtpulse.exceptions import PulseResponseError

from custom_components.adtpulse.sensor import (
    CONNECTION_STATUS_STRINGS,
    ADTPulseConnectionStatus,
)
from custom_components.adtpulse.binary_sensor import ADTPulseZoneSensor


def _zone_sensor(trouble_indicator: bool, **zone) -> ADTPulseZoneSensor:
    """Return a sensor for zone 1, a door."""
    site = MagicMock()
    site.zones_as_dict = {1: MagicMock(tags=("sensor", "doorWindow"), **zone)}
    return ADTPulseZoneSensor(MagicMock(), site, 1, trouble_indicator)


def test_trouble_type_is_the_trouble():
    """The trouble sensor says what is wrong, not whether the door is open."""
    sensor = _zone_sensor(True, state="OK", status="Low Battery")
    assert sensor.is_on
    assert sensor.extra_state_attributes == {"trouble_type": "Low Battery"}


def test_low_battery_is_trouble_not_open():
    """Pulse can report a low battery as the zone's state, still online (#43)."""
    zone = {"state": "LowBatt", "status": "Online", "last_activity_timestamp": 0}
    assert not _zone_sensor(False, **zone).is_on
    trouble = _zone_sensor(True, **zone)
    assert trouble.is_on
    assert trouble.extra_state_attributes == {"trouble_type": "Low Battery"}


@pytest.mark.parametrize("state", ["OK", "Open"])
def test_zone_without_trouble_has_no_trouble_type(state):
    """An online zone isn't in trouble, open or closed."""
    sensor = _zone_sensor(True, state=state, status="Online")
    assert not sensor.is_on
    assert sensor.extra_state_attributes == {"trouble_type": None}


def test_zone_without_activity_has_no_timestamp():
    """A zone Pulse has no activity for doesn't claim some in 1970."""
    sensor = _zone_sensor(False, state="OK", status="Online", last_activity_timestamp=0)
    assert sensor.extra_state_attributes["last_activity_timestamp"] is None


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (None, "Connection OK"),
        (PulseResponseError("empty"), "Unexpected Response"),
        (RuntimeError("new"), None),
    ],
)
def test_connection_status_is_always_a_valid_option(error, expected):
    """Home Assistant rejects a state outside the sensor's options."""
    sensor = ADTPulseConnectionStatus(MagicMock(last_exception=error))
    assert sensor.native_value == expected
    assert expected is None or expected in CONNECTION_STATUS_STRINGS
