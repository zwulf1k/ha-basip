"""Do-not-disturb and silent mode hours."""

from datetime import time

from homeassistant.components.time import TimeEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .settings import DND, SettingEntity, build

ROWS = (
    ("dnd_from", DND, ("dnd_time_from",)),
    ("dnd_to", DND, ("dnd_time_to",)),
    ("silent_from", DND, ("silence_time_from",)),
    ("silent_to", DND, ("silence_time_to",)),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities(build(entry, SettingTime, ROWS))


class SettingTime(SettingEntity, TimeEntity):
    _attr_entity_category = EntityCategory.CONFIG

    @property
    def native_value(self) -> time | None:
        try:
            hours, minutes, *_ = str(self.raw).split(":")
            return time(int(hours), int(minutes))
        except ValueError:
            return None

    async def async_set_value(self, value: time) -> None:
        # Seconds are sent only if the monitor sends them itself.
        seconds = str(self.raw).count(":") == 2
        await self.save(value.strftime("%H:%M:%S" if seconds else "%H:%M"))
