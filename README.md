# ADT Pulse for Home Assistant

Home Assistant integration for [ADT Pulse](https://portal.adtpulse.com/) security systems for both alarming/disarming, as well as sensor status (motion, door, window, etc).

![maturity_badge](https://img.shields.io/badge/maturity-Stable-green.png)
![release_badge](https://img.shields.io/github/v/release/EVWorth/hass-adtpulse.svg)
![release_date](https://img.shields.io/github/release-date/EVWorth/hass-adtpulse.svg)
[![hacs_badge](https://img.shields.io/badge/HACS-Default-orange.svg)](https://github.com/custom-components/hacs)
[![License](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](https://opensource.org/licenses/Apache-2.0)

Support the original author (rsnodgrass)
[![Buy Me A Coffee](https://img.shields.io/badge/buy%20me%20a%20coffee-donate-yellow.svg)](https://buymeacoffee.com/DYks67r)
[![Donate](https://img.shields.io/badge/Donate-PayPal-green.svg)](https://www.paypal.com/cgi-bin/webscr?cmd=_donations&business=WREP29UDAMB6G)


## Development

The maintainers are volunteers from the community and provide best effort support, so it is best to get involved and contribute!

Please feel free to commit changes and fixes. Pull requests are encouraged.

NOTE: \*Since this uses ADT's Pulse cloud service, which is not real-time, there are delays detecting state changes to panels, sensors, switches. This delay should be minimal as the integration will be pushed the data from ADT Pulse's cloud service when updates are detected. This package works fine for standard security panel interactions, as well as motion/door sensor status updates, in most cases where "real time" latency is not an issue.

This platform supports the following services:

* `alarm_arm_away`
* `alarm_arm_home`
* `alarm_disarm`
* `alarm_arm_custom_bypass`


### Alarms

While Pulse shows an alarm, the alarm panel is `triggered`, and its `alarm_type` attribute has Pulse's text for it, such as `BURGLARY ALARM` or `FIRE ALARM`. After the panel is disarmed, Pulse shows `Uncleared Alarm` and the panel stays `triggered` until it is disarmed once more.

A silent panic alarm is left out on purpose, so that it doesn't appear on screens in the house. If Pulse loses contact with the panel, the last known alarm keeps showing.

This reads the ADT Pulse website, so it can be late or missing. Don't rely on it in place of ADT's own monitoring and alerts.

### Failed arming

When an arm or disarm action fails, Home Assistant shows the error to whoever called it. Some callers, such as HomeKit or Siri, can't display it, so the integration also fires an `adtpulse_alarm_action_failed` event. It also fires when ADT accepts a command but the alarm hasn't reached the requested state 5 minutes later:

| Field | Value |
| --- | --- |
| `entity_id` | the alarm panel entity |
| `action` | the state asked for: `armed_home`, `armed_away`, `armed_night`, `armed_custom_bypass` or `disarmed` |
| `force` | `true` for a force arm |
| `message` | the error |
| `blocking_zones` | the zones that stop a normal arm, for example `["Front Door open"]` |

An automation can turn it into a notification:

```yaml
automation:
  - alias: "Alarm: notify when arming fails"
    triggers:
      - trigger: event
        event_type: adtpulse_alarm_action_failed
    actions:
      - action: notify.mobile_app_my_phone
        data:
          title: "Alarm did not change to {{ trigger.event.data.action }}"
          message: >-
            {% set z = trigger.event.data.blocking_zones %}
            {{ 'Open: ' ~ z | join(', ') if z and not trigger.event.data.force
               else trigger.event.data.message }}
```

## Verification codes

ADT Pulse requires multi-factor authentication. The first time you set up the integration, ADT emails a verification code to the contact on your account, and Home Assistant asks for it. Home Assistant then adds itself to the account's trusted devices as "Home Assistant", so later logins don't need a code.

Only one session per ADT account works at a time: logging in to Pulse elsewhere with the same username logs Home Assistant out. Create a separate ADT Pulse user for Home Assistant.


## Installation

If you have trouble with installation and configuration, visit the [ADT Pulse Home Assistant community discussion](https://community.home-assistant.io/t/adt-pulse-integration/10160/).

### Step 1: Install Custom Components

Make sure that [Home Assistant Community Store (HACS)](https://github.com/custom-components/hacs) is installed and then add the "Integration" repository: *EVWorth/hass-adtpulse*.

Note: Manual installation by direct download and copying is not supported, if you have issues, please first try installing this integration with HACS.

### Step 2: Configure ADT Pulse

To enable ADT Pulse, add `ADT Pulse` from HA Settings -> Integrations -> Add Integration. Enter the username, password and portal, then the verification code ADT emails you.

If ADT later stops trusting Home Assistant, the integration asks you to re-authenticate, and you enter a new code the same way.


## Options

This integration supports the following options:

* `poll interval`: How often to poll ADT Pulse for updates (in seconds) - default 0.75
* `keepalive interval`: How often to keep the connection alive (in minutes) - default 5
* `relogin interval`: How often to re-authenticate with ADT Pulse (in minutes) - default 120

`poll interval` will determine how quickly Home Assistant will receive updates from ADT Pulse.  The Pulse website does this in the background multiple times per second, so setting the poll interval less than a second should be fine.  Of course, this will generate more network traffic from your Home Assistant instance to the internet.

`keepalive interval` will determine how often a background call to ADT pulse to keep the connection alive will be made.  This is performed by the ADT site to automatically log out after a set time period if the user is inactive.  The default of 5 minutes should be fine, but it can be increased if needed, probably to no more than 10 minutes.  The minimum value is 1 minute, the maximum is 15 minutes.

`relogin interval` will determine how often a background call to ADT pulse will be made to re-authenticate with ADT Pulse.  The ADT servers stop responding automatically after a set time period, even if the user is still active.  This attempts to work around this issue.  The default of 120 minutes should be fine, but it can be changed if needed, probably to no more than 180 minutes. The minimum value is 20 minutes.  Frequently re-authenticating with ADT Pulse more than the default is probably not a good idea, but hasn't been tested.

## Devices

The integration provides the following devices:
* `Alarm Panel`
* `Gateway`
* `Sensors for each zone`:  These include 2 entities, one for the sensor status (i.e. Open, Closed, etc).  This sensor is named binary_sensor.{zone_name}.  The other entity is for a trouble code (i.e. low battery, tamper, etc). Trouble sensors are named binary_sensor.trouble_sensor_{zone name}

## Lovelace

#### Sensors

![Lovelace Example](https://github.com/EVWorth/hass-adtpulse/blob/main/docs/adt_motion_status.png?raw=true)

Current status of motion detectors:

```yaml
entities:
  - entity: binary_sensor.entry_motion
    name: Entry
  - entity: binary_sensor.office_motion
    name: Office
  - entity: binary_sensor.kids_room_motion
    name: Kid's Area
  - entity: binary_sensor.garage_motion
    name: Garage
type: glance
title: Motion Sensors
show_header_toggle: false
```

![Lovelace Example](https://github.com/EVWorth/hass-adtpulse/blob/main/docs/adt_motion_history.png?raw=true)

Motion detected history:

```yaml
entities:
  - entity: binary_sensor.entry_motion
    name: Entry
  - entity: binary_sensor.office_motion
    name: Office
  - entity: binary_sensor.kids_room_motion
    name: Kid's Area
  - entity: binary_sensor.garage_motion
    name: Garage
title: Motion History
type: history-graph
hours_to_show: 2
```

Door status:

```yaml
entities:
  - label: House
    type: section
  - entity: binary_sensor.front_door
    name: Front Door
  - entity: binary_sensor.office_door
    name: Office Door
  - entity: binary_sensor.garage_door
    name: Garage Door
type: entities
show_header_toggle: false
```

#### Alarm Panel

Using [Home Assistant's built-in Alarm Panel Card](https://www.home-assistant.io/lovelace/alarm-panel/):

![Lovelace Example](https://github.com/EVWorth/hass-adtpulse/blob/main/docs/adt_alarm_panel.png?raw=true)

```yaml
type: alarm-panel
entity: alarm_control_panel.adt_pulse
states:
  - arm_away
  - arm_home
  - arm_custom_bypass
```

## Automation Example

```yaml
automation:
  - alias: "Alarm: Disarmed Daytime"
    trigger:
      platform: state
      entity_id: alarm_control_panel.your_adt_alarm
      to: 'disarmed'
    condition:
      condition: sun
      before: sunset
    action:
      service: lights.turn_on
  - alias: "Alarm: Armed Away"
    trigger:
      platform: state
      entity_id: alarm_control_panel.your_adt_alarm
      to: 'armed_away'
    action:
      service: lights.turn_off
```

## See Also

* [ADT Pulse Home Assistant support community](https://community.home-assistant.io/t/adt-pulse-integration/10160/)
* [pyadtpulse](https://github.com/homeassistant-projects/pyadtpulse)
* [adt-pulse-mqtt](https://github.com/haruny/adt-pulse-mqtt)
* [ADT Pulse management portal](https://portal.adtpulse.com/)
* https://github.com/mrjackyliang/homebridge-adt-pulse

## TODO

* add notification when alarm is triggered and when alarm end

## Support

Support is currently best effort. Maintainers may or may not have access to ADTPulse directly and may need assistance from community members to troubleshoot issues or develop new solutions.m

### Not Supported

No plans to implement support for the following (however, feel free to contribute):

 * ADT Pulse cameras, lighting and dimmers


# Credits
* Current Maintainer(s): [Elliot Worth / EVWorth@](https://github.com/EVWorth)
* Huge thanks to [Robert Lippmann / rlippmann@](https://github.com/rlippmann). During 2023-2024 Richard made major contributions to pyadtpulse to support async behavior, including switching Home Assistant integration to fully use the async mechanism.
* [Ryan Snodgrass](https://github.com/rsnodgrass) for originally contributing a skeleton and initial working implementation to have a Home Assistant integration.
