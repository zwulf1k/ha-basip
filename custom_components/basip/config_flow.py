"""Config flow."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
import re
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import callback
from homeassistant.helpers import selector as sel
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo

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


class BasipOptionsFlow(OptionsFlow):
    """Lock and video for a panel, call forwarding for a monitor."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if self.config_entry.data[CONF_DEVICE_TYPE] == TYPE_MONITOR:
            return await self.async_step_bridge()
        return await self.async_step_panel()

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
