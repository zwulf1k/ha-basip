"""State of the call to the monitor."""

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .bridge import IDLE, RINGING, TALKING, MonitorBridge
from .entity import device_info
from .settings import SIP, SettingEntity, build

SIP_ROWS = (("sip_status", SIP, ("sip_status",)),)
SIP_STATES = ["ok", "offline", "error"]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([CallSensor(entry), *build(entry, SipSensor, SIP_ROWS)])


class CallSensor(SensorEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "call"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = [IDLE, RINGING, TALKING]
    _attr_should_poll = False

    def __init__(self, entry: ConfigEntry) -> None:
        self._bridge: MonitorBridge = entry.runtime_data
        self._attr_unique_id = f"{entry.unique_id}_call"
        self._attr_device_info = device_info(entry, self._bridge.info)

    @property
    def native_value(self) -> str:
        return self._bridge.state

    @property
    def extra_state_attributes(self) -> dict[str, str | None]:
        return {"last_result": self._bridge.last_result}

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._bridge.listen(self.async_write_ha_state))


class SipSensor(SettingEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_options = SIP_STATES

    @property
    def native_value(self) -> str | None:
        state = str(self.raw).lower()
        return state if state in SIP_STATES else None
