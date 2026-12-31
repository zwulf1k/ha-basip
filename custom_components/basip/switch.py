"""Monitor setting switches."""

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .settings import ANNOUNCEMENT, CALLS, DND, MOTION, STANDBY, SettingEntity, build

ROWS = (
    ("dnd", DND, ("enable_dnd_mode_schedule",)),
    ("silent", DND, ("enable_silent_mode_schedule",)),
    ("auto_pickup", CALLS, ("auto_pickup",)),
    ("auto_answer", CALLS, ("auto_answer",)),
    ("auto_hangup", CALLS, ("auto_hung_up_after_dtmf",)),
    ("call_camera", CALLS, ("camera",)),
    ("protect_unlock", CALLS, ("protect_unlock",)),
    ("hooter", CALLS, ("hooter", "enable")),
    ("announcement", ANNOUNCEMENT, ("enable",)),
    ("standby", STANDBY, ("enable",)),
    ("motion", MOTION, ("enable",)),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities(build(entry, SettingSwitch, ROWS))


class SettingSwitch(SettingEntity, SwitchEntity):
    @property
    def is_on(self) -> bool:
        return bool(self.raw)

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.save(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.save(False)
