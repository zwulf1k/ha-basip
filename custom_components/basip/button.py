"""Buttons: open the door, test call, monitor commands."""

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import BasipError
from .bridge import MonitorBridge
from .const import CONF_LOCK, DEFAULT_LOCK, DOMAIN
from .coordinator import PanelCoordinator
from .entity import device_info
from .settings import (
    ANNOUNCEMENT,
    ANNOUNCEMENT_RUN,
    PANEL_REBOOT,
    REBOOT,
    SettingEntity,
)

COMMANDS = {"announcement_run": ANNOUNCEMENT_RUN, "reboot": REBOOT, "panel_reboot": PANEL_REBOOT}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    if isinstance(entry.runtime_data, MonitorBridge):
        entities: list[ButtonEntity] = [TestCallButton(entry)]
        settings = entry.runtime_data.settings
        if settings and settings.data:
            entities.append(CommandButton(entry, settings, "reboot"))
            if ANNOUNCEMENT in settings.data:
                entities.append(CommandButton(entry, settings, "announcement_run"))
        async_add_entities(entities)
    else:
        entities = [OpenButton(entry)]
        settings = entry.runtime_data.settings
        if settings and settings.data:
            entities.append(CommandButton(entry, settings, "panel_reboot"))
        async_add_entities(entities)


class OpenButton(CoordinatorEntity[PanelCoordinator], ButtonEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "open_door"

    def __init__(self, entry: ConfigEntry) -> None:
        super().__init__(entry.runtime_data)
        self._lock = int(entry.options.get(CONF_LOCK, DEFAULT_LOCK))
        self._attr_unique_id = f"{entry.unique_id}_open"
        self._attr_device_info = device_info(entry, entry.runtime_data.info)

    async def async_press(self) -> None:
        try:
            await self.coordinator.client.open_lock(self._lock)
        except BasipError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="open_failed",
                translation_placeholders={"error": str(err)},
            ) from err


class TestCallButton(ButtonEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "test_call"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry: ConfigEntry) -> None:
        self._bridge: MonitorBridge = entry.runtime_data
        self._attr_unique_id = f"{entry.unique_id}_test_call"
        self._attr_device_info = device_info(entry, self._bridge.info)

    async def async_press(self) -> None:
        self._bridge.ring(can_open=False)


class CommandButton(SettingEntity, ButtonEntity):
    """Show the page now or reboot the device."""

    def __init__(self, *args) -> None:
        super().__init__(*args)
        if self._attr_translation_key != "announcement_run":
            self._attr_entity_category = EntityCategory.CONFIG

    async def async_press(self) -> None:
        await self.coordinator.command(COMMANDS[self._attr_translation_key])
