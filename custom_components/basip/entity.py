"""Shared device description."""

from homeassistant.const import CONF_HOST
from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.device_registry import DeviceInfo

from .const import DOMAIN


def device_info(entry: ConfigEntry, info: dict) -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, entry.unique_id or entry.entry_id)},
        manufacturer="bas-IP",
        model=info.get("device_name"),
        name=entry.title,
        sw_version=info.get("firmware_version"),
        configuration_url=f"http://{entry.data[CONF_HOST]}/",
    )
