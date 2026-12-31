"""Numeric monitor settings."""

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .settings import ANNOUNCEMENT, CALLS, SettingEntity, build

ROWS = (
    ("hooter_delay", CALLS, ("hooter", "timeout")),
    ("announcement_time", ANNOUNCEMENT, ("timeout",)),
)
LIMITS = {
    "hooter_delay": (0, 60, UnitOfTime.SECONDS),
    "announcement_time": (10, 300, UnitOfTime.MINUTES),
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

    @property
    def native_value(self) -> float | None:
        return self.raw

    async def async_set_native_value(self, value: float) -> None:
        await self.save(int(value))
