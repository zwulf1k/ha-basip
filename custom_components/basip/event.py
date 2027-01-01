"""Door panel events: ring and access."""

from homeassistant.components.event import EventDeviceClass, EventEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import ACCESS_EVENTS, BUS_EVENT
from .coordinator import PanelCoordinator
from .entity import device_info


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([RingEvent(entry), AccessEvent(entry)])


@callback
def _fire(entity: "RingEvent | AccessEvent", kind: str) -> None:
    entity.hass.bus.async_fire(
        BUS_EVENT,
        {"type": kind, "entity_id": entity.entity_id, "entry_id": entity.coordinator.config_entry.entry_id},
    )


class RingEvent(CoordinatorEntity[PanelCoordinator], EventEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "ring"
    _attr_device_class = EventDeviceClass.DOORBELL
    _attr_event_types = ["ring"]

    def __init__(self, entry: ConfigEntry) -> None:
        super().__init__(entry.runtime_data)
        self._attr_unique_id = f"{entry.unique_id}_ring"
        self._attr_device_info = device_info(entry, entry.runtime_data.info)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self.coordinator.on_ring(self._ring))

    @callback
    def _ring(self) -> None:
        self._trigger_event("ring")
        _fire(self, "ring")
        self.async_write_ha_state()


class AccessEvent(CoordinatorEntity[PanelCoordinator], EventEntity):
    """What opened the door, denials and the door sensor."""

    _attr_has_entity_name = True
    _attr_translation_key = "access"
    _attr_event_types = list(ACCESS_EVENTS)

    def __init__(self, entry: ConfigEntry) -> None:
        super().__init__(entry.runtime_data)
        self._attr_unique_id = f"{entry.unique_id}_access"
        self._attr_device_info = device_info(entry, entry.runtime_data.info)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self.coordinator.on_access(self._access))

    @callback
    def _access(self, key: str) -> None:
        self._trigger_event(key)
        self.async_write_ha_state()
        _fire(self, key)
