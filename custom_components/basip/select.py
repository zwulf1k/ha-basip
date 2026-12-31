"""Monitor language and standby screen."""

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .settings import LANGUAGE, STANDBY, SettingEntity, build

ROWS = (
    ("standby_mode", STANDBY, ("mode",)),
    ("language", LANGUAGE, ("current_language",)),
)
STANDBY_MODES = ["clock", "photo_frame", "ip_cam_mode"]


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
        section = self.coordinator.data.get(LANGUAGE, {})
        return section.get("all_supported_languages") or [self.raw]

    @property
    def current_option(self) -> str | None:
        return self.raw if self.raw in self.options else None

    async def async_select_option(self, option: str) -> None:
        await self.save(option)
