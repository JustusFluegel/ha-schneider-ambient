"""Constants for the Schneider ambient light."""

DOMAIN = "schneider_ambient"

# Options: when to disconnect. The phone app cannot connect while Home Assistant is
# connected, but every new connection makes the next command slower.
CONF_CONNECTION = "connection"
CONF_MINUTES = "minutes"
STAY_CONNECTED = "stay_connected"
AFTER_MINUTES = "after_minutes"
AFTER_ACTION = "after_action"
DEFAULT_MINUTES = 1

# Option: ask the light for its state now and then, to notice its own button and the phone
# app. Set by the self-test.
CONF_STATUS_CHECK = "status_check"
CONF_STATUS_SECONDS = "status_seconds"
DEFAULT_STATUS_SECONDS = 300
MIN_STATUS_SECONDS = 0.1
# Below this, each check would need a new connection, or none would ever end.
MIN_STATUS_SECONDS_DISCONNECTED = 60

# Action: watch the light for presses of its own button.
SERVICE_DETECT_BUTTON = "detect_button"
ATTR_DURATION = "duration"
ATTR_INTERVAL = "interval"
EVENT_CHANGE = "schneider_ambient_change"
