"""Config flow."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from contextlib import suppress
import re
from typing import Any

import voluptuous as vol

from homeassistant.components.ffmpeg import get_ffmpeg_manager
from homeassistant.components.file_upload import process_uploaded_file
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import callback
from homeassistant.helpers import selector as sel
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo

from . import pairing
from .access_flow import AccessSteps
from .api import (
    MONITOR_BASES,
    PANEL_BASES,
    BasipAuthError,
    BasipClient,
    BasipError,
)
from .const import (
    CONF_CALL_ENTITY,
    CONF_CALLER_NAME,
    CONF_DEVICE_TYPE,
    CONF_LOCK,
    CONF_NEW_VIDEO_LOGIN,
    CONF_OPEN_CODES,
    CONF_OPEN_ENTITY,
    CONF_RTSP_PASSWORD,
    CONF_RTSP_PATH,
    CONF_RTSP_PORT,
    CONF_RTSP_USERNAME,
    CONF_SAVE_PICTURES,
    CONF_SKIP_ENTITIES,
    DEFAULT_CALLER_NAME,
    DEFAULT_LOCK,
    DEFAULT_OPEN_CODES,
    DEFAULT_RTSP_PATH,
    DEFAULT_RTSP_PORT,
    DOMAIN,
    TYPE_MONITOR,
    TYPE_PANEL,
)
from .coordinator import PanelCoordinator
from .rtsp import AUTH, probe

PASSWORD = sel.TextSelector(sel.TextSelectorConfig(type=sel.TextSelectorType.PASSWORD))
VIDEO_PAUSE = 3
HOST_RE = re.compile(r"^[A-Za-z0-9.-]+$")

LOGIN = vol.Schema(
    {
        vol.Required(CONF_USERNAME, default="admin"): str,
        vol.Required(CONF_PASSWORD): PASSWORD,
        vol.Optional(CONF_RTSP_USERNAME): str,
        vol.Optional(CONF_RTSP_PASSWORD): PASSWORD,
    }
)
REAUTH = vol.Schema(
    {
        vol.Required(CONF_USERNAME, default="admin"): str,
        vol.Required(CONF_PASSWORD): PASSWORD,
    }
)
BRIDGE = vol.Schema(
    {
        vol.Optional(CONF_CALL_ENTITY): sel.EntitySelector(
            sel.EntitySelectorConfig(domain="binary_sensor")
        ),
        vol.Optional(CONF_OPEN_ENTITY): sel.EntitySelector(
            sel.EntitySelectorConfig(domain=["button", "input_button"])
        ),
        vol.Optional(CONF_SKIP_ENTITIES, default=[]): sel.EntitySelector(
            sel.EntitySelectorConfig(
                domain=["switch", "input_boolean", "binary_sensor"], multiple=True
            )
        ),
        vol.Required(CONF_CALLER_NAME, default=DEFAULT_CALLER_NAME): str,
        vol.Required(CONF_OPEN_CODES, default=DEFAULT_OPEN_CODES): str,
    }
)

PANEL_OPTIONS = vol.Schema(
    {
        vol.Optional(CONF_RTSP_USERNAME): str,
        vol.Optional(CONF_RTSP_PASSWORD): PASSWORD,
        vol.Optional(CONF_NEW_VIDEO_LOGIN, default=False): bool,
        vol.Required(CONF_SAVE_PICTURES, default=False): bool,
        vol.Required(CONF_LOCK, default=DEFAULT_LOCK): vol.All(
            sel.NumberSelector(
                sel.NumberSelectorConfig(
                    min=1, max=8, step=1, mode=sel.NumberSelectorMode.BOX
                )
            ),
            vol.Coerce(int),
        ),
        vol.Required(CONF_RTSP_PORT, default=DEFAULT_RTSP_PORT): vol.All(
            sel.NumberSelector(
                sel.NumberSelectorConfig(
                    min=1, max=65535, step=1, mode=sel.NumberSelectorMode.BOX
                )
            ),
            vol.Coerce(int),
        ),
        vol.Required(CONF_RTSP_PATH, default=DEFAULT_RTSP_PATH): str,
    }
)


TRANSPORTS = ["udp", "tcp", "tls"]
INTERVAL = (30, 900)
BUTTON_WAIT = 90


def _choice(key: str, options: list[str]) -> sel.SelectSelector:
    return sel.SelectSelector(
        sel.SelectSelectorConfig(
            options=options, translation_key=key, mode=sel.SelectSelectorMode.LIST
        )
    )


SIP_FORM = vol.Schema(
    {
        vol.Required("enabled", default=True): bool,
        vol.Required("proxy"): str,
        vol.Optional("realm"): str,
        vol.Required("user"): str,
        vol.Optional("password"): PASSWORD,
        vol.Optional("user_id"): str,
        vol.Optional("outbound"): str,
        vol.Required("transport", default="udp"): _choice("transport", TRANSPORTS),
        vol.Required("registration_interval", default=60): vol.All(
            sel.NumberSelector(
                sel.NumberSelectorConfig(
                    min=INTERVAL[0],
                    max=INTERVAL[1],
                    step=1,
                    mode=sel.NumberSelectorMode.BOX,
                )
            ),
            vol.Coerce(int),
        ),
    }
)


NETWORK_TRIES = 15
NETWORK_PAUSE = 2
NETWORK_FORM = vol.Schema(
    {
        vol.Required("dhcp", default=False): bool,
        **{vol.Optional(key): str for key in pairing.ADDRESS_FIELDS},
    }
)


class BasipConfigFlow(ConfigFlow, domain=DOMAIN):
    """Ask for the address, then branch by device type."""

    VERSION = 1

    def __init__(self) -> None:
        self._host = ""
        self._info: dict[str, Any] = {}

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return BasipOptionsFlow()

    async def _probe(self, host: str) -> str | None:
        """Identify the device. Returns an error code."""
        if not HOST_RE.match(host):
            return "invalid_host"
        try:
            info = await BasipClient(async_get_clientsession(self.hass), host).info()
        except BasipError:
            return "cannot_connect"
        if info["device_type"] not in (TYPE_PANEL, TYPE_MONITOR):
            return "unsupported"
        self._host, self._info = host, info
        await self.async_set_unique_id(info.get("device_serial_number") or host)
        self._abort_if_unique_id_configured(updates={CONF_HOST: host})
        self.context["title_placeholders"] = {"name": self._title}
        return None

    @property
    def _title(self) -> str:
        return f"bas-IP {str(self._info.get('device_name', '')).upper()}".strip()

    async def _next(self) -> ConfigFlowResult:
        if self._info["device_type"] == TYPE_MONITOR:
            return await self.async_step_bridge()
        return await self.async_step_login()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors = {}
        if user_input is not None:
            error = await self._probe(user_input[CONF_HOST].strip())
            if error is None:
                return await self._next()
            errors["base"] = error
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema({vol.Required(CONF_HOST): str}), user_input
            ),
            errors=errors,
        )

    async def async_step_dhcp(
        self, discovery_info: DhcpServiceInfo
    ) -> ConfigFlowResult:
        if error := await self._probe(discovery_info.ip):
            return self.async_abort(reason=error)
        return await self._next()

    async def _check_login(
        self, host: str, data: Mapping[str, Any], kind: str = TYPE_PANEL
    ) -> str | None:
        client = BasipClient(
            async_get_clientsession(self.hass),
            host,
            data[CONF_USERNAME],
            data[CONF_PASSWORD],
            MONITOR_BASES if kind == TYPE_MONITOR else PANEL_BASES,
        )
        try:
            await client.login()
        except BasipAuthError:
            return "invalid_auth"
        except BasipError:
            return "cannot_connect"
        return None

    async def async_step_login(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors = {}
        if user_input is not None:
            error = await self._check_login(self._host, user_input)
            if error is None:
                return self.async_create_entry(
                    title=self._title,
                    data={
                        CONF_HOST: self._host,
                        CONF_DEVICE_TYPE: TYPE_PANEL,
                        **user_input,
                    },
                )
            errors["base"] = error
        return self.async_show_form(step_id="login", data_schema=LOGIN, errors=errors)

    async def async_step_bridge(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is None:
            return self.async_show_form(step_id="bridge", data_schema=BRIDGE)
        return self.async_create_entry(
            title=self._title,
            data={CONF_HOST: self._host, CONF_DEVICE_TYPE: TYPE_MONITOR},
            options=user_input,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return await self._relogin(
            "reauth_confirm", self._get_reauth_entry(), user_input
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Set or change the password of an existing device."""
        return await self._relogin(
            "reconfigure", self._get_reconfigure_entry(), user_input
        )

    async def _relogin(
        self, step: str, entry: ConfigEntry, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        errors = {}
        if user_input is not None:
            error = await self._check_login(
                entry.data[CONF_HOST], user_input, entry.data[CONF_DEVICE_TYPE]
            )
            if error is None:
                return self.async_update_reload_and_abort(
                    entry, data_updates=user_input
                )
            errors["base"] = error
        return self.async_show_form(step_id=step, data_schema=REAUTH, errors=errors)


class BasipOptionsFlow(AccessSteps, OptionsFlow):
    """Menu for a panel, call forwarding for a monitor."""

    def __init__(self) -> None:
        self._monitor = ""
        self._mode: pairing.PanelMode | None = None
        self._target: pairing.Address | None = None
        self._written = False
        self._button: asyncio.Task[bool] | None = None
        self._rang = False
        self._sip_before: tuple[dict[str, Any], bool] | None = None
        self._sip_typed: dict[str, Any] = {}
        self._network: dict[str, str] | None = None
        self._network_now: dict[str, Any] = {}

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if self.config_entry.data[CONF_DEVICE_TYPE] == TYPE_MONITOR:
            return await self.async_step_bridge()
        return self.async_show_menu(
            step_id="init", menu_options=["panel", "pair", "sound", "access", "sip", "network"]
        )

    @property
    def _client(self) -> BasipClient | None:
        """The client of a working panel."""
        if self.config_entry.state is not ConfigEntryState.LOADED:
            return None
        return self.config_entry.runtime_data.client

    # --- panel and monitor ---

    async def async_step_pair(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose one of the monitors Home Assistant already knows."""
        if (client := self._client) is None:
            return self.async_abort(reason="not_loaded")
        monitors = {
            entry.entry_id: entry
            for entry in self.hass.config_entries.async_loaded_entries(DOMAIN)
            if entry.data[CONF_DEVICE_TYPE] == TYPE_MONITOR
        }
        if not monitors:
            return self.async_abort(reason="no_monitor")
        errors = {}
        if user_input is not None and (entry := monitors.get(user_input["monitor"])):
            settings = entry.runtime_data.settings
            if settings is None:
                errors["base"] = "monitor_login"
            else:
                try:
                    self._target = await pairing.monitor_address(settings.client)
                    self._mode = await pairing.panel_mode(client)
                except BasipError:
                    errors["base"] = "address_unknown"
                else:
                    self._monitor = entry.title
                    return await self.async_step_pair_review()
        options = [
            sel.SelectOptionDict(value=key, label=entry.title)
            for key, entry in monitors.items()
        ]
        return self.async_show_form(
            step_id="pair",
            data_schema=vol.Schema(
                {
                    vol.Required("monitor", default=next(iter(monitors))): sel.SelectSelector(
                        sel.SelectSelectorConfig(
                            options=options, mode=sel.SelectSelectorMode.LIST
                        )
                    )
                }
            ),
            errors=errors,
        )

    async def async_step_pair_review(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show both addresses. Nothing is written until the user asks."""
        if self._mode.kind != "apartment":
            step, options = "pair_shared", ["pair_button", "pair_write"]
        elif self._mode.address == self._target:
            step, options = "pair_same", ["pair_button"]
        else:
            step, options = "pair_differs", ["pair_write", "pair_button"]
        return self.async_show_menu(
            step_id=step,
            menu_options=options,
            description_placeholders={
                "monitor": self._monitor,
                "monitor_address": str(self._target),
                "panel_address": str(self._mode.address or self._mode.kind),
            },
        )

    # One screen with three texts.
    async_step_pair_same = async_step_pair_review
    async_step_pair_differs = async_step_pair_review
    async_step_pair_shared = async_step_pair_review

    async def async_step_pair_write(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if (client := self._client) is None:
            return self.async_abort(reason="not_loaded")
        try:
            await pairing.set_panel_address(client, self._mode, self._target)
        except BasipError:
            try:
                await pairing.write_mode(client, self._mode.raw)
            except BasipError:
                return self.async_abort(
                    reason="pair_broken",
                    description_placeholders={
                        "panel_address": str(self._mode.address or self._mode.kind)
                    },
                )
            return self.async_abort(reason="pair_rejected")
        self._written = True
        return await self.async_step_pair_button()

    async def async_step_pair_button(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Wait for a real press: only it follows the path of a visitor."""
        if self._button is None:
            if self._client is None:
                return self.async_abort(reason="not_loaded")
            self._button = self.hass.async_create_task(
                self._pressed(self.config_entry.runtime_data)
            )
        if not self._button.done():
            return self.async_show_progress(
                step_id="pair_button",
                progress_action="pair_button",
                progress_task=self._button,
            )
        self._rang, self._button = self._button.result(), None
        return self.async_show_progress_done(
            next_step_id="pair_rang" if self._rang else "pair_silent"
        )

    @staticmethod
    async def _pressed(panel: PanelCoordinator) -> bool:
        rang = asyncio.Event()
        stop = panel.on_ring(rang.set)
        try:
            async with asyncio.timeout(BUTTON_WAIT):
                await rang.wait()
        except TimeoutError:
            return False
        finally:
            stop()
        return True

    @callback
    def async_remove(self) -> None:
        """The dialog was closed while waiting."""
        if self._button:
            self._button.cancel()

    async def async_step_pair_rang(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """The panel has called. Only a person knows whether the monitor rang."""
        undo = ["pair_undo"] if self._written else []
        return self.async_show_menu(
            step_id="pair_rang", menu_options=["pair_done", "pair_button", *undo]
        )

    async def async_step_pair_silent(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        undo = ["pair_undo"] if self._written else []
        return self.async_show_menu(
            step_id="pair_silent", menu_options=["pair_button", *undo, "pair_done"]
        )

    async def async_step_pair_done(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return self.async_abort(reason="pair_done")

    async def async_step_pair_undo(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        before = str(self._mode.address or self._mode.kind)
        try:
            await pairing.write_mode(self._client, self._mode.raw)
        except (AttributeError, BasipError):
            return self.async_abort(
                reason="pair_broken", description_placeholders={"panel_address": before}
            )
        return self.async_abort(reason="pair_undone")

    # --- sounds ---

    async def async_step_sound(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Upload an own sound, or return the factory one when no file is given."""
        if (client := self._client) is None:
            return self.async_abort(reason="not_loaded")
        errors = {}
        if user_input is not None:
            path = pairing.SOUND_PATHS[user_input["sound"]]
            try:
                if upload := user_input.get("file"):
                    await pairing.upload_sound(client, path, await self._wav(upload))
                elif user_input["factory"]:
                    await pairing.restore_sound(client, path)
                else:
                    errors["base"] = "no_file"
            except (ValueError, OSError):
                errors["base"] = "not_audio"
            except BasipError:
                errors["base"] = "sound_rejected"
            if not errors:
                await self.config_entry.runtime_data.settings.async_request_refresh()
                return self.async_abort(
                    reason="sound_saved" if upload else "sound_restored"
                )
        return self.async_show_form(
            step_id="sound",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(
                    {
                        vol.Required("sound", default="ringback"): _choice(
                            "sound", list(pairing.SOUND_PATHS)
                        ),
                        vol.Optional("file"): sel.FileSelector(
                            sel.FileSelectorConfig(accept="audio/*")
                        ),
                        vol.Optional("factory", default=False): bool,
                    }
                ),
                {k: v for k, v in (user_input or {}).items() if k != "file"},
            ),
            errors=errors,
            description_placeholders={"seconds": str(pairing.SOUND_SECONDS)},
        )

    async def _wav(self, upload: str) -> bytes:
        uploaded = process_uploaded_file(self.hass, upload)
        source = await self.hass.async_add_executor_job(uploaded.__enter__)
        try:
            return await pairing.convert(get_ffmpeg_manager(self.hass).binary, source)
        finally:
            await self.hass.async_add_executor_job(
                uploaded.__exit__, None, None, None
            )

    # --- SIP server ---

    async def async_step_sip(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """SIP account of the panel. The saved password is never shown."""
        if (client := self._client) is None:
            return self.async_abort(reason="not_loaded")
        if self._sip_before is None:
            try:
                account = await client.read(pairing.SIP_ACCOUNT)
                switch = await client.read(pairing.SIP_ENABLE) or {}
            except BasipError:
                return self.async_abort(reason="not_loaded")
            if account is None:
                return self.async_abort(reason="no_sip")
            self._sip_before = account, bool(switch.get("sip_enable"))
        account, enabled = self._sip_before
        errors = {}
        if user_input is not None:
            password = user_input.get("password") or ""
            if password and not 6 <= len(password) <= 31:
                errors["password"] = "password_length"
            else:
                try:
                    await pairing.save_sip(
                        client,
                        pairing.sip_body(account, user_input),
                        user_input["enabled"],
                    )
                except BasipError:
                    errors["base"] = "sip_rejected"
                else:
                    self._sip_typed = user_input
                    if not user_input["enabled"]:
                        return self.async_abort(reason="sip_off")
                    if await pairing.sip_registered(client):
                        return self.async_abort(reason="sip_saved")
                    return await self.async_step_sip_failed()
        shown = user_input or self._sip_typed or {**account, "enabled": enabled}
        names = {str(key) for key in SIP_FORM.schema} - {"password"}
        return self.async_show_form(
            step_id="sip",
            data_schema=self.add_suggested_values_to_schema(
                SIP_FORM,
                {k: v for k, v in shown.items() if k in names and v is not None},
            ),
            errors=errors,
        )

    async def async_step_sip_failed(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """The server did not accept the panel."""
        return self.async_show_menu(
            step_id="sip_failed", menu_options=["sip", "sip_undo", "sip_keep"]
        )

    async def async_step_sip_keep(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return self.async_abort(reason="sip_kept")

    async def async_step_sip_undo(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        account, enabled = self._sip_before
        # A hidden password cannot be put back, only kept.
        lost = bool(self._sip_typed.get("password")) and not account.get("password")
        try:
            await pairing.save_sip(
                self._client,
                {**account, "password": account.get("password") or pairing.SAME_PASSWORD},
                enabled,
            )
        except (AttributeError, BasipError):
            return self.async_abort(reason="sip_undo_failed")
        return self.async_abort(reason="sip_undone_password" if lost else "sip_undone")

    # --- network ---

    async def async_step_network(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Address of the panel. Applied only after a second confirmation."""
        if (client := self._client) is None:
            return self.async_abort(reason="not_loaded")
        errors = {}
        if user_input is None:
            try:
                now = await client.read(pairing.NETWORK)
            except BasipError:
                return self.async_abort(reason="not_loaded")
            if now is None:
                return self.async_abort(reason="no_network")
            self._network_now = now
        elif user_input["dhcp"]:
            self._network = None
            return await self.async_step_network_confirm()
        elif values := pairing.check_network(user_input):
            self._network = values
            return await self.async_step_network_confirm()
        else:
            errors["base"] = "bad_network"
        shown = user_input or self._network_now
        return self.async_show_form(
            step_id="network",
            data_schema=self.add_suggested_values_to_schema(
                NETWORK_FORM, {k: v for k, v in shown.items() if v is not None}
            ),
            errors=errors,
        )

    async def async_step_network_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        new = self._network
        return self.async_show_menu(
            step_id="network_static" if new else "network_dhcp",
            menu_options=["network_apply", "network_cancel"],
            description_placeholders={
                "old": str(self._network_now.get("ip_address")),
                "new": new["ip_address"] if new else "DHCP",
            },
        )

    # One screen with two texts.
    async_step_network_static = async_step_network_confirm
    async_step_network_dhcp = async_step_network_confirm

    async def async_step_network_cancel(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return self.async_abort(reason="network_cancelled")

    async def async_step_network_apply(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if (client := self._client) is None:
            return self.async_abort(reason="not_loaded")
        with suppress(BasipError):
            # The panel may move before it answers, so look for it afterwards.
            await pairing.set_network(client, self._network)
        entry = self.config_entry
        host = self._network["ip_address"] if self._network else entry.data[CONF_HOST]
        if ":" in entry.data[CONF_HOST] and self._network:
            host += ":" + entry.data[CONF_HOST].partition(":")[2]
        if not await self._found(host):
            return self.async_abort(
                reason="network_lost", description_placeholders={"host": host}
            )
        self.hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_HOST: host}
        )
        self.hass.config_entries.async_schedule_reload(entry.entry_id)
        return self.async_abort(
            reason="network_saved", description_placeholders={"host": host}
        )

    async def _found(self, host: str) -> bool:
        """The same panel answers at this address."""
        probe_client = BasipClient(async_get_clientsession(self.hass), host)
        for attempt in range(NETWORK_TRIES):
            await asyncio.sleep(NETWORK_PAUSE if attempt else NETWORK_PAUSE * 2)
            with suppress(BasipError):
                info = await probe_client.info()
                return (
                    info.get("device_serial_number") or host
                ) == self.config_entry.unique_id
        return False

    # --- video and lock ---

    async def async_step_bridge(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is None:
            return self._form("bridge", BRIDGE)
        return self.async_create_entry(data=user_input)

    async def async_step_panel(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """An empty video password means "keep the current one"."""
        entry = self.config_entry
        saved = {
            CONF_RTSP_USERNAME: entry.data.get(CONF_RTSP_USERNAME),
            **entry.options,
        }
        errors = {}
        if user_input is not None:
            data = {**user_input}
            password = data.get(CONF_RTSP_PASSWORD)
            if data.pop(CONF_NEW_VIDEO_LOGIN, False):
                try:
                    user, password = await entry.runtime_data.client.new_video_login()
                except (AttributeError, BasipError):
                    errors["base"] = "video_not_set"
                else:
                    data |= {CONF_RTSP_USERNAME: user, CONF_RTSP_PASSWORD: password}
                    # The panel needs a moment to accept the new password.
                    await asyncio.sleep(VIDEO_PAUSE)
            elif password:
                login = data.get(CONF_RTSP_USERNAME) or entry.data[CONF_USERNAME]
                video = await probe(
                    entry.data[CONF_HOST],
                    data[CONF_RTSP_PORT],
                    data[CONF_RTSP_PATH].lstrip("/"),
                    login,
                    password,
                )
                if video.status == AUTH:
                    errors["base"] = "video_auth"
            elif old := entry.options.get(CONF_RTSP_PASSWORD):
                data[CONF_RTSP_PASSWORD] = old
            if not errors:
                return self.async_create_entry(data=data)
            saved = user_input
        # The saved password is never sent back to the form.
        shown = {
            key: value
            for key, value in saved.items()
            if value is not None and key != CONF_RTSP_PASSWORD
        }
        return self.async_show_form(
            step_id="panel",
            data_schema=self.add_suggested_values_to_schema(PANEL_OPTIONS, shown),
            errors=errors,
        )

    def _form(self, step: str, schema: vol.Schema) -> ConfigFlowResult:
        return self.async_show_form(
            step_id=step,
            data_schema=self.add_suggested_values_to_schema(
                schema, self.config_entry.options
            ),
        )
