"""Poll the door panel log."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
import logging
import time
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import BasipAuthError, BasipClient, BasipError, event_key
from .const import ACCESS_EVENTS, CALL_EVENT_PREFIX, DOMAIN, SCAN_INTERVAL
from .rtsp import OFFLINE, Video

if TYPE_CHECKING:
    from .settings import SettingsCoordinator

_LOGGER = logging.getLogger(__name__)
SAME_CALL = 120.0
RINGING, ANSWERED, MISSED, FINISHED = "ringing", "answered", "missed", "finished"


def _is_call(key: str) -> bool:
    """A visitor's call. Calls from the web page of the panel do not count."""
    return key.startswith(CALL_EVENT_PREFIX) and not key.endswith("_web")


def call_outcome(items: list[dict[str, Any]]) -> str | None:
    """What the log says about the newest call.

    Firmware puts the outcome in the same row or in a later one.
    """
    rows = sorted(
        (item for item in items if isinstance(item.get("timestamp"), int)),
        key=lambda item: item["timestamp"],
        reverse=True,
    )
    outcome = None
    for item in rows:
        text = f"{event_key(item)} {item.get('info')}"
        if outcome is None:
            if "answered_true" in text:
                outcome = ANSWERED
            elif "answered_false" in text or event_key(item).endswith("call_missed"):
                outcome = MISSED
        if _is_call(event_key(item)):
            return outcome or RINGING
    return None


async def reload_if_updated(
    hass: HomeAssistant, entry: ConfigEntry, client: BasipClient, info: dict[str, Any]
) -> None:
    """Set the device up again when it comes back with other firmware."""
    try:
        now = await client.info()
    except BasipError:
        return
    if now.get("firmware_version") != info.get("firmware_version"):
        info["firmware_version"] = now.get("firmware_version")
        hass.config_entries.async_schedule_reload(entry.entry_id)


class PanelCoordinator(DataUpdateCoordinator[None]):
    """Detect new calls in the panel log."""

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, client: BasipClient, info: dict
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=SCAN_INTERVAL,
        )
        self.client = client
        self.info = info
        self.video = Video(OFFLINE)
        self.rtsp: tuple[str, int, str, str, str] = ("", 0, "", "", "")
        self.settings: SettingsCoordinator | None = None
        # Runs when a lost panel answers again.
        self._last: int | None = None
        self._rang = self._since = -SAME_CALL
        self.last_call: str | None = None
        self._at_last: set[str] = set()
        self._listeners_ring: list[Callable[[], None]] = []
        self._listeners_access: list[Callable[[str], None]] = []

    @callback
    def on_ring(self, action: Callable[[], None]) -> Callable[[], None]:
        self._listeners_ring.append(action)
        return lambda: self._listeners_ring.remove(action)

    @callback
    def on_access(self, action: Callable[[str], None]) -> Callable[[], None]:
        self._listeners_access.append(action)
        return lambda: self._listeners_access.remove(action)

    async def _async_update_data(self) -> None:
        try:
            items = await self.client.call_log()
        except BasipAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except BasipError as err:
            raise UpdateFailed(str(err)) from err
        if not self.last_update_success:
            await reload_if_updated(self.hass, self.config_entry, self.client, self.info)
        first = self._last is None
        keys = self._fresh(items)
        calls = [key for key in keys if _is_call(key)]
        # A missed call may be logged as a second row for the same ring.
        repeat = time.monotonic() - self._rang < SAME_CALL
        if any(not (repeat and key.endswith("missed")) for key in calls):
            self._rang = time.monotonic()
            for action in self._listeners_ring:
                action()
        self._follow_call(items, bool(calls) and not first)
        for key in keys:
            if key in ACCESS_EVENTS:
                for access in self._listeners_access:
                    access(key)

    def _follow_call(self, items: list[dict[str, Any]], new: bool) -> None:
        """Outcome of the newest call. Old firmware may never report it."""
        if new:
            self._since = time.monotonic()
        outcome = call_outcome(items)
        if outcome == RINGING and time.monotonic() - self._since > SAME_CALL:
            outcome = FINISHED
        self.last_call = outcome

    def _fresh(self, items: list[dict[str, Any]]) -> list[str]:
        """Events newer than the last seen row, oldest first.

        Only the panel's own timestamps are compared: its clock may be wrong.
        """
        rows = [
            (item["timestamp"], event_key(item))
            for item in items
            if isinstance(item.get("timestamp"), int)
        ]
        newest = max((stamp for stamp, _ in rows), default=0)
        last, seen = self._last, self._at_last
        if last is not None and rows and newest < last:
            # The panel clock was set back or the log was cleared.
            last = None
        fresh = {
            (stamp, key)
            for stamp, key in rows
            if last is not None
            and (stamp > last or (stamp == last and key not in seen))
        }
        if rows or self._last is None:
            keys = {key for stamp, key in rows if stamp == newest}
            self._at_last = keys | (seen if newest == last else set())
            self._last = newest
        return [key for _, key in sorted(fresh)]
