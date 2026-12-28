"""ADT Pulse client that also reports which alarm is sounding.

pyadtpulse reads whether the panel is armed from the orb page, but drops the
text beside it that says an alarm is going off, such as "Armed Away. BURGLARY
ALARM.". This keeps that text. It can go once pyadtpulse reports alarms itself.
"""

import re
import logging

from lxml import html
from pyadtpulse.pyadtpulse_async import PyADTPulseAsync

logger = logging.getLogger(__name__)

# What Pulse shows after an alarm, until someone clears it by disarming again.
UNCLEARED_ALARM = "Uncleared Alarm"
# A silent panic alarm must not show up on screens near whoever caused it.
SILENT_ALARMS = {"silent panic alarm"}
STATUS_UNAVAILABLE = "status unavailable"


def _summary_phrases(tree: html.HtmlElement) -> list[str]:
    """Return the phrases of the orb's status text, such as "All Quiet"."""
    summary = tree.find(".//div[@id='divOrbTextSummary']")
    if summary is None:
        # the summary page, read at login
        summary = tree.find(".//span[@class='p_boldNormalTextLarge']")
    if summary is None:
        return []
    phrases = re.split(r"[.,\n]", summary.text_content())
    return [" ".join(phrase.split()) for phrase in phrases if phrase.strip()]


def read_alarm_type(tree: html.HtmlElement, previous: str | None) -> str | None:
    """Return the alarm an orb or summary page shows, or None if there is none.

    Any phrase ending in "alarm" counts, so that an alarm Pulse words in a way
    not seen before is still reported. An active alarm is returned ahead of
    "Uncleared Alarm".

    A page without a status, or with "Status Unavailable", says nothing about
    the alarm: losing contact with the panel doesn't end one. It returns
    previous.
    """
    phrases = _summary_phrases(tree)
    if not phrases or phrases[0].lower() == STATUS_UNAVAILABLE:
        return previous
    alarms = [
        phrase
        for phrase in phrases
        if phrase.lower().endswith(" alarm") and phrase.lower() not in SILENT_ALARMS
    ]
    for alarm in alarms:
        if alarm.lower() != UNCLEARED_ALARM.lower():
            return alarm
    return UNCLEARED_ALARM if alarms else None


class ADTPulseClient(PyADTPulseAsync):
    """PyADTPulseAsync that also keeps the alarm shown on the orb page."""

    __slots__ = ("_alarm_type",)

    def __init__(self, *args, **kwargs):
        """Initialize the client. Takes the arguments of PyADTPulseAsync."""
        self._alarm_type: str | None = None
        super().__init__(*args, **kwargs)

    @property
    def alarm_type(self) -> str | None:
        """Return the alarm Pulse shows, such as "BURGLARY ALARM", or None."""
        return self._alarm_type

    async def _update_site(self, tree: html.HtmlElement) -> None:
        """Read the alarm from a page before pyadtpulse updates the site."""
        alarm_type = read_alarm_type(tree, self._alarm_type)
        if alarm_type != self._alarm_type:
            logger.info("ADT Pulse alarm changed to %s", alarm_type)
            self._alarm_type = alarm_type
        await super()._update_site(tree)
