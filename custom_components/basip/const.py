"""Constants for the bas-IP integration."""

from datetime import timedelta

DOMAIN = "basip"

CONF_DEVICE_TYPE = "device_type"
CONF_RTSP_USERNAME = "rtsp_username"
CONF_RTSP_PASSWORD = "rtsp_password"
CONF_RTSP_PORT = "rtsp_port"
CONF_RTSP_PATH = "rtsp_path"
CONF_LOCK = "lock"
CONF_NEW_VIDEO_LOGIN = "new_video_login"

CONF_CALL_ENTITY = "call_entity"
CONF_OPEN_ENTITY = "open_entity"
CONF_SKIP_ENTITIES = "skip_entities"
CONF_CALLER_NAME = "caller_name"
CONF_OPEN_CODES = "open_codes"

TYPE_PANEL = "panel"
TYPE_MONITOR = "monitor"

DEFAULT_RTSP_PORT = 8554
DEFAULT_RTSP_PATH = "ch01"
DEFAULT_LOCK = 1
DEFAULT_CALLER_NAME = "Intercom"
# "#" opens the first lock by default on bas-IP panels.
DEFAULT_OPEN_CODES = "#"

SCAN_INTERVAL = timedelta(seconds=2)
RING_TIMEOUT = 60
TALK_TIMEOUT = 60

# Call events in the panel log share this prefix.
CALL_EVENT_PREFIX = "outgoing_call"

# Panel log events about the door and access.
ACCESS_EVENTS = (
    "access_granted_by_valid_identifier",
    "access_granted_by_master_code",
    "access_granted_by_api_call",
    "access_granted_by_remote_server_api_call",
    "access_granted_by_call_host",
    "lock_was_opened_by_exit_btn",
    "access_denied_by_not_valid_identifier",
    "access_denied_by_not_valid_input_code",
    "access_denied_by_unknown_card",
    "access_denied_by_unknown_qr",
    "access_denied_by_remote_server_api_call",
    "access_denied_by_web_api_call",
    "door_was_opened",
    "door_was_closed",
    "door_sensor_was_opened",
    "door_sensor_was_closed",
    "door_was_not_closed_too_long",
    "emergency_lock_is_opened",
)

SETTINGS_INTERVAL = timedelta(seconds=30)
PANEL_SETTINGS_INTERVAL = timedelta(minutes=5)

CONF_SAVE_PICTURES = "save_pictures"
# Pictures kept per panel in the media folder.
KEEP_PICTURES = 200
# Rings and access events on the Home Assistant event bus.
BUS_EVENT = "basip_event"
