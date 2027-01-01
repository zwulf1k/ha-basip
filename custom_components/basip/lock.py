"""The door as a lock, for voice assistants and HomeKit.

The panel reports no lock state: it shows "unlocked" for a few seconds after
Home Assistant opens it, then "locked" again. Disabled by default.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.lock import LockEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import BasipError
from .const import CONF_LOCK, DEFAULT_LOCK, DOMAIN
from .coordinator import PanelCoordinator
from .entity import device_info

RELOCK = 5


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([DoorLock(entry)])


class DoorLock(CoordinatorEntity[PanelCoordinator], LockEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "door_lock"
    _attr_entity_registry_enabled_default = False
    _attr_is_locked = True

    def __init__(self, entry: ConfigEntry) -> None:
        super().__init__(entry.runtime_data)
        self._lock = int(entry.options.get(CONF_LOCK, DEFAULT_LOCK))
        self._relock: CALLBACK_TYPE | None = None
        self._attr_unique_id = f"{entry.unique_id}_lock"
        self._attr_device_info = device_info(entry, entry.runtime_data.info)

    async def async_unlock(self, **kwargs: Any) -> None:
        try:
            await self.coordinator.client.open_lock(self._lock)
        except BasipError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="open_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        self._cancel()
        self._attr_is_locked = False
        self.async_write_ha_state()
        self._relock = async_call_later(self.hass, RELOCK, self._locked)

    async def async_lock(self, **kwargs: Any) -> None:
        """The panel closes by itself."""
        self._locked()

    @callback
    def _locked(self, _now: Any = None) -> None:
        self._cancel()
        self._attr_is_locked = True
        self.async_write_ha_state()

    @callback
    def _cancel(self) -> None:
        if self._relock:
            self._relock()
            self._relock = None

    async def async_will_remove_from_hass(self) -> None:
        self._cancel()
