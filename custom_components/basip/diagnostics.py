"""Diagnostics without passwords, addresses, serial numbers or keys."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

# Settings sections hold network and SIP accounts: only their names are reported.
REDACT = {
    "host", "username", "password", "rtsp_username", "rtsp_password",
    "device_serial_number", "unique_id", "title", "call_entity", "open_entity",
    "skip_entities", "caller_name", "open_codes",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    data = getattr(entry, "runtime_data", None)
    settings = getattr(data, "settings", None)
    video = getattr(data, "video", None)
    return {
        "entry": async_redact_data(entry.as_dict(), REDACT),
        "device": async_redact_data(getattr(data, "info", {}) or {}, REDACT),
        "settings_sections": sorted(settings.data or {}) if settings else [],
        "video": None if video is None else {
            "status": video.status, "video": video.video, "audio": video.audio,
        },
        "last_call": getattr(data, "last_call", None),
    }
