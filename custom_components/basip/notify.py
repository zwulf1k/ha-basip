"""Text message on the monitor screen."""

from uuid import uuid4

from homeassistant.components.notify import NotifyEntity, NotifyEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .settings import SettingEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities(
        [MonitorMessage(entry, entry.runtime_data.settings, "message")]
        if entry.runtime_data.settings and entry.runtime_data.settings.data
        else []
    )


class MonitorMessage(SettingEntity, NotifyEntity):
    _attr_supported_features = NotifyEntityFeature.TITLE

    async def async_send_message(self, message: str, title: str | None = None) -> None:
        subject = title or "Home Assistant"
        await self.coordinator.message(
            {
                "author": "Home Assistant",
                "subject": subject,
                "body": message,
                "type": "info",
                "announce_token": str(uuid4()),
            }
        )
