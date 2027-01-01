"""Calls and the SIP connection."""

from datetime import datetime, timedelta

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .bridge import IDLE, RINGING, TALKING, MonitorBridge
from .coordinator import ANSWERED, FINISHED, MISSED, RINGING as CALLING, PanelCoordinator
from .entity import device_info
from .settings import NETWORK, NTP, SIP, UPTIME, SettingEntity, build

SIP_ROWS = (("sip_status", SIP, ("sip_status",)),)
SIP_STATES = ["ok", "offline", "error"]
NETWORK_ROWS = (
    ("ip_address", NETWORK, ("ip_address",)),
    ("netmask", NETWORK, ("mask",)),
    ("gateway", NETWORK, ("gateway",)),
    ("dns", NETWORK, ("dns",)),
    ("dhcp", NETWORK, ("dhcp",)),
    ("ntp_server", NTP, ("custom_server",)),
)
# The panel counts from its start; smaller jumps are the polling itself.
SAME_START = timedelta(minutes=2)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    if isinstance(entry.runtime_data, PanelCoordinator):
        async_add_entities(
            [
                LastCallSensor(entry),
                *build(entry, PanelSipSensor, SIP_ROWS),
                *build(entry, NetworkSensor, NETWORK_ROWS),
                *build(entry, StartedSensor, (("started", UPTIME, ("uptime_millis",)),)),
            ]
        )
        return
    async_add_entities(
        [
            CallSensor(entry),
            *build(entry, SipSensor, SIP_ROWS),
            *build(entry, NetworkSensor, NETWORK_ROWS),
        ]
    )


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


class PanelSipSensor(SipSensor):
    """Most panels work without a server, so the user turns this on."""

    _attr_entity_registry_enabled_default = False


class LastCallSensor(CoordinatorEntity[PanelCoordinator], SensorEntity):
    """Did anyone answer the door."""

    _attr_has_entity_name = True
    _attr_translation_key = "last_call"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = [CALLING, ANSWERED, MISSED, FINISHED]

    def __init__(self, entry: ConfigEntry) -> None:
        super().__init__(entry.runtime_data)
        self._attr_unique_id = f"{entry.unique_id}_last_call"
        self._attr_device_info = device_info(entry, entry.runtime_data.info)

    @property
    def native_value(self) -> str | None:
        return self.coordinator.last_call


class NetworkSensor(SettingEntity, SensorEntity):
    """Where the panel is in the network. Changed only from the options."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self) -> str | None:
        value = self.raw
        if isinstance(value, bool):
            return "on" if value else "off"
        return str(value) if value not in (None, "") else None


class StartedSensor(SettingEntity, SensorEntity):
    """When the panel last started: a restart shows up in the history."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _started: datetime | None = None

    @property
    def native_value(self) -> datetime | None:
        try:
            up = timedelta(milliseconds=int(self.raw))
        except (TypeError, ValueError, OverflowError):
            return None
        started = (dt_util.utcnow() - up).replace(microsecond=0)
        if self._started is None or abs(started - self._started) > SAME_START:
            self._started = started
        return self._started
