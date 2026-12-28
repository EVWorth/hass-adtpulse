"""Tests for the ADT Pulse sensors."""

from unittest.mock import MagicMock

import pytest
from pyadtpulse.exceptions import PulseResponseError

from custom_components.adtpulse.sensor import (
    CONNECTION_STATUS_STRINGS,
    ADTPulseConnectionStatus,
)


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
