"""Device settings: read, write and the shared entity base."""

from __future__ import annotations

import asyncio
import copy
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
    UpdateFailed,
)

from .api import BasipAuthError, BasipClient, BasipError
from .const import DOMAIN, PANEL_SETTINGS_INTERVAL, SETTINGS_INTERVAL
from .coordinator import reload_if_updated
from .entity import device_info

_LOGGER = logging.getLogger(__name__)

DND = "/main/dnd"
CALLS = "/intercom/advanced"
ANNOUNCEMENT = "/advanced/announcement"
STANDBY = "/advanced/standby"
MOTION = "/security/motiondetector"
LANGUAGE = "/language"
SIP = "/sip/status"
NETWORK = "/network/settings"
SECTIONS = (DND, CALLS, ANNOUNCEMENT, STANDBY, MOTION, LANGUAGE, SIP, NETWORK)

AUTO_ANSWER = "/device/call/auto_answer"
DIAL_TIME = "/device/call/dial/timeout"
TALK_TIME = "/device/call/talk/timeout"
VOLUME = "/device/settings/volume"
LIGHT = "/device/camera/light_settings"
PANEL_LANGUAGE = "/device/language"
CALL_SOUND = "/advanced/notification/call-start"
ANSWER_SOUND = "/advanced/notification/conversation-start"
RING_TONE = "/advanced/notification/ringing/tone/sound"
NTP = "/network/ntp"
DROP_ON_OPEN = "/device/call/drop/lock-open"
FORWARD_MODE = "/forward/mode"
UPTIME = "/device/uptime"
PANEL_SECTIONS = (
    AUTO_ANSWER,
    DIAL_TIME,
    TALK_TIME,
    VOLUME,
    LIGHT,
    PANEL_LANGUAGE,
    CALL_SOUND,
    ANSWER_SOUND,
    RING_TONE,
    SIP,
    NTP,
    DROP_ON_OPEN,
    FORWARD_MODE,
    NETWORK,
    UPTIME,
)
# Running this path is a GET request: it must never be polled.
PANEL_REBOOT = "/system/reboot/run"

ANNOUNCEMENT_RUN = "/advanced/announcement/run"
REBOOT = "/system/reboot"
MESSAGES = "/link/announcements"


class SettingsCoordinator(DataUpdateCoordinator[dict[str, dict[str, Any]]]):
    """Poll the settings sections the firmware supports."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: BasipClient,
        info: dict,
        sections: tuple[str, ...] = SECTIONS,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} settings",
            update_interval=(
                SETTINGS_INTERVAL if sections is SECTIONS else PANEL_SETTINGS_INTERVAL
            ),
        )
        self.client = client
        self.info = info
        self._sections = sections
        self._missing: set[str] = set()
        self._write_lock = asyncio.Lock()

    async def _async_update_data(self) -> dict[str, dict[str, Any]]:
        data = {}
        failed: BasipError | None = None
        # A write must not interleave with reading old values.
        async with self._write_lock:
            for path in self._sections:
                if path in self._missing:
                    continue
                try:
                    section = await self.client.read(path)
                except BasipAuthError as err:
                    raise ConfigEntryAuthFailed(str(err)) from err
                except BasipError as err:
                    # One failing section does not disable the others.
                    failed = err
                    continue
                if section is None:
                    self._missing.add(path)
                else:
                    data[path] = section
        if failed and not data:
            raise UpdateFailed(str(failed)) from failed
        if not self.last_update_success:
            await reload_if_updated(self.hass, self.config_entry, self.client, self.info)
        return data

    async def change(self, path: str, keys: tuple[str, ...], value: Any) -> None:
        """Change one field and send the rest of the section back unchanged."""
        async with self._write_lock:
            try:
                section = await self.client.read(path)
                if section is None:
                    raise BasipError("the firmware does not support this setting")
                body = copy.deepcopy(section)
                target = body
                for key in keys[:-1]:
                    target = target[key]
                target[keys[-1]] = value
                if path == CALLS:
                    # These settings are saved one at a time.
                    await self.client.write(
                        f"{CALLS}/{CALL_PATHS[keys[0]]}", {keys[0]: body[keys[0]]}
                    )
                elif path == LANGUAGE:
                    await self.client.write(LANGUAGE, {"language": value})
                elif path == PANEL_LANGUAGE:
                    await self.client.run(path, {"language": value})
                elif path == RING_TONE:
                    # The rest of this section describes the sound file.
                    await self.client.write(path, {keys[0]: value})
                else:
                    await self.client.write(path, body)
            except BasipError as err:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="monitor_failed",
                    translation_placeholders={"error": str(err)},
                ) from err
            except (KeyError, TypeError) as err:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="monitor_failed",
                    translation_placeholders={"error": "unexpected answer"},
                ) from err
        self.async_set_updated_data({**self.data, path: body})

    async def command(self, path: str) -> None:
        try:
            await self.client.run(path)
        except BasipError as err:
            raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="monitor_failed",
                    translation_placeholders={"error": str(err)},
                ) from err

    async def message(self, body: dict[str, Any]) -> None:
        try:
            await self.client.write(MESSAGES, body)
        except BasipError as err:
            raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="monitor_failed",
                    translation_placeholders={"error": str(err)},
                ) from err


CALL_PATHS = {
    "camera": "camera",
    "auto_pickup": "autopickup",
    "auto_answer": "autoanswer",
    "auto_hung_up_after_dtmf": "autohungup",
    "hooter": "hooter",
    "protect_unlock": "protectunlock",
}


def dig(data: Any, keys: tuple[str, ...]) -> Any:
    """Value under nested keys, or None."""
    for key in keys:
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


class SettingEntity(CoordinatorEntity[SettingsCoordinator]):
    """One field of one settings section."""

    _attr_has_entity_name = True

    def __init__(
        self,
        entry: ConfigEntry,
        coordinator: SettingsCoordinator,
        name: str,
        path: str | None = None,
        keys: tuple[str, ...] = (),
    ) -> None:
        super().__init__(coordinator)
        self._path, self._keys = path, keys
        self._attr_translation_key = name
        self._attr_unique_id = f"{entry.unique_id}_{name}"
        self._attr_device_info = device_info(entry, coordinator.info)

    @property
    def available(self) -> bool:
        return super().available and (
            self._path is None or self._path in self.coordinator.data
        )

    @property
    def raw(self) -> Any:
        return dig(self.coordinator.data.get(self._path), self._keys)

    async def save(self, value: Any) -> None:
        await self.coordinator.change(self._path, self._keys, value)


def build(entry: ConfigEntry, cls: type, rows: tuple) -> list:
    """Entities for the fields the monitor actually returned."""
    coordinator = entry.runtime_data.settings
    if coordinator is None or not coordinator.data:
        return []
    return [
        cls(entry, coordinator, name, path, keys)
        for name, path, keys in rows
        if dig(coordinator.data.get(path), keys) is not None
    ]
