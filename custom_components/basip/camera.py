"""Door panel camera."""

from urllib.parse import quote

from homeassistant.components import ffmpeg
from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import BasipError
from .const import (
    CONF_RTSP_PASSWORD,
    CONF_RTSP_PATH,
    CONF_RTSP_PORT,
    CONF_RTSP_USERNAME,
    DEFAULT_RTSP_PATH,
    DEFAULT_RTSP_PORT,
)
from .coordinator import PanelCoordinator
from .entity import device_info
from .rtsp import AUTH



async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([PanelCamera(entry)])


def rtsp_parts(entry: ConfigEntry) -> tuple[str, int, str, str, str]:
    """Stream host, port, path, username and password.

    Falls back to the panel login when no separate one is set.
    """
    data = {**entry.data, **entry.options}
    return (
        data[CONF_HOST],
        int(data.get(CONF_RTSP_PORT, DEFAULT_RTSP_PORT)),
        data.get(CONF_RTSP_PATH, DEFAULT_RTSP_PATH).lstrip("/"),
        data.get(CONF_RTSP_USERNAME) or data[CONF_USERNAME],
        data.get(CONF_RTSP_PASSWORD) or data[CONF_PASSWORD],
    )


def rtsp_url(parts: tuple[str, int, str, str, str]) -> str:
    """Stream URL including credentials."""
    host, port, path, user, password = parts
    login = f"{quote(user, safe='')}:{quote(password, safe='')}"
    return f"rtsp://{login}@{host}:{port}/{path}"


class PanelCamera(CoordinatorEntity[PanelCoordinator], Camera):
    _attr_has_entity_name = True
    _attr_name = None

    def __init__(self, entry: ConfigEntry) -> None:
        CoordinatorEntity.__init__(self, entry.runtime_data)
        Camera.__init__(self)
        self._url = rtsp_url(entry.runtime_data.rtsp)
        self._video = entry.runtime_data.video
        if self._video.status != AUTH:
            self._attr_supported_features = CameraEntityFeature.STREAM
        self._attr_unique_id = f"{entry.unique_id}_camera"
        self._attr_device_info = device_info(entry, entry.runtime_data.info)

    @property
    def extra_state_attributes(self) -> dict[str, str | None]:
        return {
            "video": self._video.status,
            "video_codec": self._video.video,
            "audio_codec": self._video.audio,
        }

    async def stream_source(self) -> str | None:
        # Without a valid password there is no stream, only snapshots.
        return None if self._video.status == AUTH else self._url

    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        try:
            if image := await self.coordinator.client.snapshot():
                return image
        except BasipError:
            pass
        if self._video.status == AUTH:
            return None
        return await ffmpeg.async_get_image(
            self.hass, self._url, width=width, height=height
        )
