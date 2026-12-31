"""URL of the page the monitor shows in standby."""

from homeassistant.components.text import TextEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .settings import ANNOUNCEMENT, SettingEntity, build

ROWS = (("announcement_url", ANNOUNCEMENT, ("url",)),)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities(build(entry, SettingText, ROWS))


class SettingText(SettingEntity, TextEntity):
    _attr_entity_category = EntityCategory.CONFIG
    _attr_native_max = 255
    _attr_pattern = r"((https?|rtsp)://\S+)?"

    @property
    def native_value(self) -> str:
        return str(self.raw)[:255]

    async def async_set_value(self, value: str) -> None:
        await self.save(value)
