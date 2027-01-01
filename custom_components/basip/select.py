"""Language and standby screen."""

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .settings import (
    FORWARD_MODE,
    LANGUAGE,
    PANEL_LANGUAGE,
    STANDBY,
    SettingEntity,
    build,
)

ROWS = (
    ("standby_mode", STANDBY, ("mode",)),
    ("language", LANGUAGE, ("current_language",)),
    ("language", PANEL_LANGUAGE, ("current_language",)),
    ("forward_mode", FORWARD_MODE, ("forward_mode",)),
)
STANDBY_MODES = ["clock", "photo_frame", "ip_cam_mode"]
FORWARD_MODES = {"AllAtOnce": "all_at_once", "OneByOne": "one_by_one"}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities(build(entry, SettingSelect, ROWS))


class SettingSelect(SettingEntity, SelectEntity):
    _attr_entity_category = EntityCategory.CONFIG

    @property
    def options(self) -> list[str]:
        if self._path == STANDBY:
            return STANDBY_MODES
        if self._path == FORWARD_MODE:
            return list(FORWARD_MODES.values())
        section = self.coordinator.data.get(self._path, {})
        return section.get("all_supported_languages") or [self.raw]

    @property
    def current_option(self) -> str | None:
        value = self.raw
        if self._path == FORWARD_MODE:
            value = FORWARD_MODES.get(str(value))
        return value if value in self.options else None

    async def async_select_option(self, option: str) -> None:
        if self._path == FORWARD_MODE:
            option = next(k for k, v in FORWARD_MODES.items() if v == option)
        await self.save(option)
