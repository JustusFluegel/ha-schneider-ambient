> [!WARNING]
> This is a Proof of Concept only, not production quality code.

# Schneider ambient light for Home Assistant

A light with on/off, brightness, colour temperature and automatic daylight mode, for
mirror and ambient lights that the "Schneider ambient lighting" app (W. Schneider+Co)
controls. Works through Home Assistant's own Bluetooth adapter and through ESPHome
Bluetooth proxies.

## Install

1. In Home Assistant 2026.11 or newer, open Settings > Marketplace, choose **Add from link**
   in the upper right and enter `https://github.com/JustusFluegel/ha-schneider-ambient`.
   With older versions, use Custom repositories in the HACS menu, type Integration.
2. Install it and restart Home Assistant.
3. Close the phone app. The light should show up under Settings > Devices & services
   as discovered. If not, add it here:

[![Add the integration](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=schneider_ambient)

To install by hand, copy `custom_components/schneider_ambient` into the `custom_components`
folder in your Home Assistant config folder and restart.

Needs Home Assistant 2026.10 or newer.

## Bluetooth proxies

Home Assistant picks the adapter or proxy for each connection, so nothing needs to be set
here. The proxy must be able to connect, not only listen:

    esp32_ble_tracker:
    bluetooth_proxy:
      active: true

## Good to know

- **Connection:** the phone app can only connect while Home Assistant is disconnected. Under
  Settings > Devices & services > Schneider Ambient Light, the cogwheel lets you choose
  between staying connected, disconnecting some minutes after the last command (1 by
  default) and disconnecting after every action. The first command after a disconnect takes
  longer.
- **Status check:** setup tests whether the light reports its real state: it sets a level,
  waits 10 seconds and checks, then does the same for off and on. If all checks are right,
  Home Assistant asks for the state every 300 seconds. If not, it shows what it last sent.
  The cogwheel lets you change this and the interval, and Reconfigure in the entry's menu
  repeats the test.
- **Noticing the light's own button quickly:** choose "Stay connected" and a short interval,
  such as 0.2 seconds. If you disconnect in between, the shortest interval is 60 seconds.
- **Brightness** is the same percentage as in the app. The light supports 10 to 100 %, so
  anything lower becomes 10 %.
- **Mode:** manual, or automatic daylight with the light's standard curve or your own curve
  from the app. Setting brightness or colour switches back to manual. Turning off and on
  keeps the mode.
- Home Assistant sets the light's clock when it connects, as the app does, because the
  daylight curve depends on it.

## Detecting button presses (experimental)

It is not known yet what the light reports when its button is pressed. To find out:

1. Open Settings > Developer tools > Actions and choose **Detect button presses
   (experimental)**.
2. Pick the light, a duration and a polling interval (0.05 to 10 seconds, 0.2 by default).
3. Perform the action and press the button on the light a few times.

When the time is over, the response lists everything that changed, with the time and the raw
bytes. `button_pressed` is true if the light reported a press the way the app expects it.
Every change is also sent at once as a `schneider_ambient_change` event, which automations
can use. The action only reads and does not switch the light.

As YAML:

    action: schneider_ambient.detect_button
    target:
      entity_id: light.schneider_light_1234
    data:
      duration: 30
      interval: 0.2

## Problems

If the light is listed under Settings > Connectivity > Bluetooth but is not discovered,
check its name there. A proxy that only scans passively sees the name but not the service,
and then the light is only recognised if the name starts with `WSC`.

Add this to `configuration.yaml`, restart, try again and look at the log:

    logger:
      logs:
        custom_components.schneider_ambient: debug

## Disclaimer

Unofficial. Not affiliated with W. Schneider+Co or Schneider Electric.
