"""Tests for reading alarms from ADT Pulse pages."""

from unittest.mock import AsyncMock, patch

import pytest
from lxml import html
from pyadtpulse.site import ADTPulseSite

from custom_components.adtpulse.pulse_client import ADTPulseClient, read_alarm_type

# the markup of a real orb page; its alarm texts come from homebridge-adt-pulse
ORB = """
<html><body><canvas id="ic_orb" orb="{orb}"></canvas>
<div id="divOrbTextSummary">
    <span class="p_boldNormalTextLarge"><span id="spanOrbStatusText">{status}</span>\
&nbsp;<span id="spanOrbSensorStatusText">{sensors}</span></span>
    {notes}
</div>
<table><tr class="p_listRow"><td>Smoke Alarm</td></tr></table></body></html>
"""


def _orb(status: str, sensors: str, notes: str = "", orb: str = "x"):
    return html.fromstring(
        ORB.format(status=status, sensors=sensors, notes=notes, orb=orb)
    )


@pytest.mark.parametrize(
    ("status", "sensors", "notes", "expected"),
    [
        ("Disarmed.", "All Quiet.", "", None),
        ("Armed Away.", "1 Sensor Open.", "", None),
        ("Disarmed.", "Sensor Problem.", "", None),
        ("Armed Away.", "BURGLARY ALARM.", "", "BURGLARY ALARM"),
        ("Armed Stay.", "2 Sensors Open, FIRE ALARM.", "", "FIRE ALARM"),
        ("Disarmed.", "Carbon Monoxide Alarm.", "", "Carbon Monoxide Alarm"),
        ("Disarmed.", "Uncleared Alarm.", "", "Uncleared Alarm"),
        (
            "Armed Away.",
            "All Quiet.",
            "<div>EXIT FAULT ALARM</div>",
            "EXIT FAULT ALARM",
        ),
        ("Disarmed.", "Uncleared Alarm, WATER ALARM.", "", "WATER ALARM"),
        ("Disarmed.", "SILENT PANIC ALARM.", "", None),
    ],
)
def test_read_alarm_type(status, sensors, notes, expected):
    """Every phrase ending in "alarm" is an alarm, except a silent one."""
    assert read_alarm_type(_orb(status, sensors, notes), None) == expected


def test_losing_contact_does_not_end_an_alarm():
    """Only a page with a status can say that the alarm is over."""
    unavailable = _orb("Status Unavailable.", "")
    assert read_alarm_type(unavailable, "BURGLARY ALARM") == "BURGLARY ALARM"
    other_page = html.fromstring("<html><body>Sorry</body></html>")
    assert read_alarm_type(other_page, "BURGLARY ALARM") == "BURGLARY ALARM"
    assert read_alarm_type(_orb("Disarmed.", "All Quiet."), "FIRE ALARM") is None


async def test_client_reads_alarms_from_each_update():
    """Pyadtpulse's own update passes its page through this client.

    This runs pyadtpulse's real async_update(), so it fails if a new release
    stops calling the method the client extends.
    """
    client = ADTPulseClient("user@example.com", "test-password", "fingerprint")
    client._site = ADTPulseSite(client._pulse_connection, "1", "Home")
    pages = [
        _orb("Armed Away.", "All Quiet."),
        _orb("Armed Away.", "BURGLARY ALARM."),
        _orb("Disarmed.", "Uncleared Alarm."),
        _orb("Disarmed.", "All Quiet."),
    ]
    seen = []
    with (
        patch.object(
            type(client._pulse_connection),
            "async_query_orb",
            AsyncMock(side_effect=pages),
        ),
        patch.object(
            ADTPulseSite, "async_update_zone_activity", AsyncMock(return_value=set())
        ),
    ):
        for _ in pages:
            await client.async_update()
            seen.append((client.site.alarm_control_panel.status, client.alarm_type))
    assert seen == [
        ("away", None),
        ("away", "BURGLARY ALARM"),
        ("off", "Uncleared Alarm"),
        ("off", None),
    ]
