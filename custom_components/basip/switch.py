"""Setting switches."""

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .settings import (
    ANNOUNCEMENT,
    ANSWER_SOUND,
    AUTO_ANSWER,
    CALL_SOUND,
    CALLS,
    DND,
    DROP_ON_OPEN,
    LIGHT,
    MOTION,
    NTP,
    RING_TONE,
    STANDBY,
    SettingEntity,
    build,
)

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
    ("panel_answer", AUTO_ANSWER, ("is_enabled",)),
    ("call_sound", CALL_SOUND, ("is_enabled",)),
    ("answer_sound", ANSWER_SOUND, ("is_enabled",)),
    ("ring_tone", RING_TONE, ("status",)),
    ("light_gray", LIGHT, ("grayscale",)),
    ("light_in_talk", LIGHT, ("only_in_talk",)),
    ("ntp", NTP, ("enabled",)),
    ("drop_on_open", DROP_ON_OPEN, ("is_enabled",)),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities(build(entry, SettingSwitch, ROWS))


class SettingSwitch(SettingEntity, SwitchEntity):
    def __init__(self, *args) -> None:
        super().__init__(*args)
        if self._attr_translation_key in ("ntp", "drop_on_open"):
            self._attr_entity_category = EntityCategory.CONFIG

    @property
    def is_on(self) -> bool:
        return bool(self.raw)

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.save(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.save(False)
