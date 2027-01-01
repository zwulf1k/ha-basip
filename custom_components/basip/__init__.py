"""bas-IP intercoms: door panel and indoor monitor."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import MONITOR_BASES, PANEL_BASES, BasipClient, BasipError
from .bridge import MonitorBridge
from .camera import rtsp_parts
from .const import CONF_DEVICE_TYPE, DOMAIN, TYPE_MONITOR
from .coordinator import PanelCoordinator
from .rtsp import AUTH, probe
from .settings import PANEL_SECTIONS, SettingsCoordinator

PANEL_PLATFORMS = [
    Platform.BUTTON,
    Platform.CAMERA,
    Platform.EVENT,
    Platform.IMAGE,
    Platform.LOCK,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
]
MONITOR_PLATFORMS = [
    Platform.BUTTON,
    Platform.NOTIFY,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.TEXT,
    Platform.TIME,
]


def _platforms(entry: ConfigEntry) -> list[Platform]:
    if entry.data[CONF_DEVICE_TYPE] == TYPE_MONITOR:
        return MONITOR_PLATFORMS
    return PANEL_PLATFORMS


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    monitor = entry.data[CONF_DEVICE_TYPE] == TYPE_MONITOR
    client = BasipClient(
        async_get_clientsession(hass),
        entry.data[CONF_HOST],
        entry.data.get(CONF_USERNAME),
        entry.data.get(CONF_PASSWORD),
        MONITOR_BASES if monitor else PANEL_BASES,
    )
    try:
        info = await client.info()
    except BasipError as err:
        raise ConfigEntryNotReady(str(err)) from err

    if monitor:
        bridge = MonitorBridge(hass, entry, info)
        if entry.data.get(CONF_PASSWORD):
            # A wrong password does not stop calls: HA just asks for a new one.
            bridge.settings = SettingsCoordinator(hass, entry, client, info)
            await bridge.settings.async_refresh()
            if not bridge.settings.last_update_success and not client.rejected:
                raise ConfigEntryNotReady("The monitor did not return its settings")
        entry.runtime_data = bridge
        entry.async_on_unload(bridge.start())
    else:
        coordinator = PanelCoordinator(hass, entry, client, info)
        await coordinator.async_config_entry_first_refresh()
        await _find_video(entry, coordinator)
        _report_video(hass, entry, coordinator.video.status == AUTH)
        # Without its settings a panel still shows video and rings.
        coordinator.settings = SettingsCoordinator(
            hass, entry, client, info, PANEL_SECTIONS
        )
        await coordinator.settings.async_refresh()
        entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, _platforms(entry))
    entry.async_on_unload(entry.add_update_listener(_reload))
    return True


async def _find_video(entry: ConfigEntry, coordinator: PanelCoordinator) -> None:
    """Probe the stream. If the configured password fails, ask the panel for it."""
    parts = rtsp_parts(entry)
    video = await probe(*parts)
    if video.status == AUTH:
        try:
            user, password = await coordinator.client.video_login()
        except BasipError:
            user = password = None
        if user and password:
            parts = (*parts[:3], user, password)
            video = await probe(*parts)
    coordinator.rtsp, coordinator.video = parts, video


def _report_video(hass: HomeAssistant, entry: ConfigEntry, wrong: bool) -> None:
    """Tell the user in Repairs that the video needs its own password."""
    issue = f"video_login_{entry.entry_id}"
    if not wrong:
        ir.async_delete_issue(hass, DOMAIN, issue)
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="video_login",
        translation_placeholders={"name": entry.title},
    )


async def _reload(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, _platforms(entry))
