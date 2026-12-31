"""Forward calls from another intercom to a bas-IP monitor."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_ENTITY_ID, CONF_HOST, STATE_OFF, STATE_ON
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers.event import async_track_state_change_event

from .const import (
    CONF_CALL_ENTITY,
    CONF_CALLER_NAME,
    CONF_OPEN_CODES,
    CONF_OPEN_ENTITY,
    CONF_SKIP_ENTITIES,
    DEFAULT_CALLER_NAME,
    DEFAULT_OPEN_CODES,
    RING_TIMEOUT,
    TALK_TIMEOUT,
)
from .settings import SettingsCoordinator
from .sip import SipCall

_LOGGER = logging.getLogger(__name__)

IDLE, RINGING, TALKING = "idle", "ringing", "talking"


class MonitorBridge:
    """Call the monitor when another intercom rings."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, info: dict) -> None:
        self.hass = hass
        self.entry = entry
        self.info = info
        self.settings: SettingsCoordinator | None = None
        self.state = IDLE
        self.last_result: str | None = None
        self._options = {**entry.data, **entry.options}
        self._call: SipCall | None = None
        self._task: asyncio.Task | None = None
        self._listeners: list[Callable[[], None]] = []

    @callback
    def start(self) -> Callable[[], None]:
        """Watch the ring sensor."""
        source = self._options.get(CONF_CALL_ENTITY)
        unsub = (
            async_track_state_change_event(self.hass, [source], self._changed)
            if source
            else lambda: None
        )

        @callback
        def stop() -> None:
            unsub()
            if self._call:
                self._call.cancel()

        return stop

    def busy(self) -> list[str]:
        """Active modes in which the other intercom answers by itself."""
        return [
            entity
            for entity in self._options.get(CONF_SKIP_ENTITIES, [])
            if self.hass.states.is_state(entity, STATE_ON)
        ]

    @callback
    def listen(self, update: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(update)
        return lambda: self._listeners.remove(update)

    @callback
    def _set(self, state: str) -> None:
        self.state = state
        for update in self._listeners:
            update()

    @callback
    def _changed(self, event: Event[EventStateChangedData]) -> None:
        old, new = event.data["old_state"], event.data["new_state"]
        if new is None:
            return
        if new.state == STATE_ON and old is not None and old.state == STATE_OFF:
            if busy := self.busy():
                _LOGGER.debug("Not calling the monitor, active: %s", busy)
            else:
                self.ring(can_open=True)
        elif new.state != STATE_ON and self._call and not self._call.answered:
            self._call.cancel()

    @callback
    def ring(self, can_open: bool) -> None:
        """Start a call. A test call never opens the door."""
        if self._task and not self._task.done():
            return
        self._task = self.entry.async_create_background_task(
            self.hass, self._run(can_open), "basip-ring"
        )

    async def _run(self, can_open: bool) -> None:
        codes = self._options.get(CONF_OPEN_CODES, DEFAULT_OPEN_CODES)

        async def on_open() -> None:
            target = self._options.get(CONF_OPEN_ENTITY)
            if not can_open or not target:
                return
            await self.hass.services.async_call(
                target.split(".")[0], "press", {ATTR_ENTITY_ID: target}, blocking=True
            )

        self._call = SipCall(
            self._options[CONF_HOST],
            self._options.get(CONF_CALLER_NAME, DEFAULT_CALLER_NAME),
            [code.strip().upper() for code in codes.split(",")],
            on_open,
            lambda: self._set(TALKING),
        )
        self._set(RINGING)
        try:
            self.last_result = await self._call.run(RING_TIMEOUT, TALK_TIMEOUT)
        except OSError as err:
            self.last_result = "failed"
            _LOGGER.warning("Could not call the monitor: %s", err)
        finally:
            self._call = None
            self._set(IDLE)
