"""Pictures taken at the last ring and the last granted access."""

from __future__ import annotations

import logging
from pathlib import Path

from homeassistant.components.image import ImageEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .api import BasipError
from .const import CONF_SAVE_PICTURES, KEEP_PICTURES
from .coordinator import PanelCoordinator
from .entity import device_info

_LOGGER = logging.getLogger(__name__)
GRANTED = "access_granted"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([PanelPicture(hass, entry, "last_ring"), PanelPicture(hass, entry, "last_access")])


def _save(folder: Path, name: str, data: bytes) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(data)
    for old in sorted(folder.glob("*.jpg"), reverse=True)[KEEP_PICTURES:]:
        old.unlink(missing_ok=True)


class PanelPicture(ImageEntity):
    """A failed capture keeps the previous picture."""

    _attr_has_entity_name = True

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, kind: str) -> None:
        super().__init__(hass)
        self._entry = entry
        self._coordinator: PanelCoordinator = entry.runtime_data
        self._kind = kind
        self._picture: bytes | None = None
        self._attr_translation_key = kind
        self._attr_unique_id = f"{entry.unique_id}_{kind}"
        self._attr_device_info = device_info(entry, self._coordinator.info)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if self._kind == "last_ring":
            self.async_on_remove(self._coordinator.on_ring(self._take))
        else:
            self.async_on_remove(self._coordinator.on_access(self._access))

    @callback
    def _access(self, key: str) -> None:
        if key.startswith(GRANTED):
            self._take()

    @callback
    def _take(self) -> None:
        self._entry.async_create_background_task(
            self.hass, self._capture(), f"basip {self._kind} picture"
        )

    async def _capture(self) -> None:
        try:
            picture = await self._coordinator.client.snapshot()
        except BasipError as err:
            _LOGGER.warning("No picture for %s: %s", self._kind, err)
            return
        if not picture:
            return
        now = dt_util.now()
        self._picture = picture
        self._attr_image_last_updated = now
        self.async_write_ha_state()
        media = self.hass.config.media_dirs.get("local")
        if media and self._entry.options.get(CONF_SAVE_PICTURES):
            name = f"{now:%Y%m%d-%H%M%S}-{self._kind}.jpg"
            try:
                await self.hass.async_add_executor_job(
                    _save, Path(media) / "basip" / self._entry.entry_id, name, picture
                )
            except OSError as err:
                _LOGGER.warning("Picture not saved: %s", err)

    async def async_image(self) -> bytes | None:
        return self._picture
