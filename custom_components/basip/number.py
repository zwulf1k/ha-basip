"""Numeric settings."""

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .settings import (
    ANNOUNCEMENT,
    CALLS,
    DIAL_TIME,
    LIGHT,
    TALK_TIME,
    VOLUME,
    SettingEntity,
    build,
)

ROWS = (
    ("hooter_delay", CALLS, ("hooter", "timeout")),
    ("announcement_time", ANNOUNCEMENT, ("timeout",)),
    ("volume", VOLUME, ("volume_level",)),
    ("dial_time", DIAL_TIME, ("dial_timeout",)),
    ("talk_time", TALK_TIME, ("talk_timeout",)),
    ("light_level", LIGHT, ("luma",)),
    ("light_time", LIGHT, ("duration",)),
)
LIMITS = {
    "hooter_delay": (0, 60, UnitOfTime.SECONDS),
    "announcement_time": (10, 300, UnitOfTime.MINUTES),
    "volume": (1, 6, None),
    "dial_time": (35, 180, UnitOfTime.SECONDS),
    "talk_time": (60, 86400, UnitOfTime.SECONDS),
    "light_level": (0, 255, None),
    "light_time": (0, 600, UnitOfTime.SECONDS),
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities(build(entry, SettingNumber, ROWS))


class SettingNumber(SettingEntity, NumberEntity):
    _attr_entity_category = EntityCategory.CONFIG
    _attr_mode = NumberMode.BOX
    _attr_native_step = 1

    def __init__(self, *args) -> None:
        super().__init__(*args)
        low, high, unit = LIMITS[self._attr_translation_key]
        self._attr_native_min_value, self._attr_native_max_value = low, high
        self._attr_native_unit_of_measurement = unit
        if self._attr_translation_key in ("volume", "light_level"):
            self._attr_mode = NumberMode.SLIDER

    @property
    def native_value(self) -> float | None:
        try:
            return int(self.raw)
        except (TypeError, ValueError):
            return None

    async def async_set_native_value(self, value: float) -> None:
        await self.save(int(value))
