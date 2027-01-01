"""Lock, door codes and keys of a panel, from the options menu.

Codes are typed into forms and sent to the panel. They are never shown back,
logged or put into entity states, and every change is confirmed first.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
import re
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigFlowResult
from homeassistant.helpers import selector as sel
from homeassistant.helpers.translation import async_get_translations
from homeassistant.util import dt as dt_util

from .api import BasipClient, BasipError
from .const import DOMAIN

LOCK = "/access/general/lock"
EXIT_BUTTON = "/access/exit/button/toggle"
REG_FAIL = "/device/sip/regfailunlock"
DOOR = "/access/door/sensor"
MASTER = "/access/general/unlock/card/master"
INPUT_CODE = "/access/general/unlock/input/code"
KEYS = "/access/identifier"

LOCKS = (1, 2)
LOCK_TYPES = ["electromagnetic", "electromechanical"]
KEY_TYPES = ["card", "ukey", "code", "qr", "license_plate"]
KEY_LOCKS = ["first", "second", "all"]
OWNERS = ["owner", "guest"]
NUMBERS = {
    "card": r"\d{1,20}|([0-9A-Fa-f]{2}[-:]){7}[0-9A-Fa-f]{2}",
    "ukey": r"\d{1,20}|([0-9A-Fa-f]{2}[-:]){7}[0-9A-Fa-f]{2}",
    "code": r"\d{4,10}",
    "qr": r"[^\s]{5,12}",
    "license_plate": r".{1,100}",
}
SECRET = sel.TextSelector(sel.TextSelectorConfig(type=sel.TextSelectorType.PASSWORD))
MOMENT = sel.DateTimeSelector()


def _box(low: int, high: int) -> vol.All:
    return vol.All(
        sel.NumberSelector(
            sel.NumberSelectorConfig(
                min=low, max=high, step=1, mode=sel.NumberSelectorMode.BOX
            )
        ),
        vol.Coerce(int),
    )


def _list(options: list[str], key: str) -> sel.SelectSelector:
    return sel.SelectSelector(
        sel.SelectSelectorConfig(
            options=options, translation_key=key, mode=sel.SelectSelectorMode.DROPDOWN
        )
    )


async def list_keys(client: BasipClient) -> list[dict[str, Any]]:
    """All identifiers, page by page."""
    items: list[dict[str, Any]] = []
    for page in range(1, 26):
        data = await client.read(f"{KEYS}/items", {"limit": "20", "page_number": str(page)})
        if data is None:
            raise BasipError("the panel has no key list")
        items += data.get("list_items") or []
        pages = ((data.get("list_option") or {}).get("pagination") or {}).get(
            "total_pages", 1
        )
        if page >= pages:
            break
    return items


def key_label(item: dict[str, Any]) -> str:
    """Who and what, without the number itself."""
    owner = item.get("identifier_owner") or {}
    label = f"{owner.get('name') or '?'} · {item.get('identifier_type')} · {item.get('lock')}"
    until = ((item.get("valid") or {}).get("time") or {})
    if not until.get("is_permanent", True) and until.get("to"):
        label += f" · → {dt_util.as_local(dt_util.utc_from_timestamp(until['to'])):%d.%m.%Y %H:%M}"
    return label


def key_body(data: dict[str, Any]) -> dict[str, Any] | str:
    """A new identifier, or the name of the error."""
    kind = data["identifier_type"]
    number = data["number"].strip()
    if not re.fullmatch(NUMBERS[kind], number):
        return "bad_number"
    name = data["name"].strip()
    if not name or len(name) > 100:
        return "bad_name"
    start, end = data.get("valid_from"), data.get("valid_to")
    time: dict[str, Any] = {"is_permanent": True, "from": None, "to": None}
    if start or end:
        moments = [dt_util.parse_datetime(str(x)) if x else None for x in (start, end)]
        if moments[1] is None:
            return "bad_dates"
        begin = moments[0] or dt_util.now()
        begin, finish = (
            x if x.tzinfo else x.replace(tzinfo=dt_util.DEFAULT_TIME_ZONE)
            for x in (begin, moments[1])
        )
        if finish <= begin:
            return "bad_dates"
        time = {
            "is_permanent": False,
            "from": int(begin.timestamp()),
            "to": int(finish.timestamp()),
        }
    passes = data.get("max_passes")
    return {
        "identifier_owner": {"name": name, "type": data["owner"]},
        # Translation keys are lower case, the panel wants its own name.
        "identifier_type": "inputCode" if kind == "code" else kind,
        "identifier_number": number,
        "lock": data["lock"],
        "valid": {
            "time": time,
            "passes": {"is_permanent": not passes, "max_passes": passes or 0},
        },
    }


class AccessSteps:
    """Steps of the "Lock and codes" menu, mixed into the options flow."""

    _pending: list[Callable[[], Awaitable[None]]]
    _changes: str = ""
    _read: dict[str, Any]
    _keys: dict[str, str]

    async def async_step_access(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if self._client is None:
            return self.async_abort(reason="not_loaded")
        return self.async_show_menu(
            step_id="access",
            menu_options=[
                "key_add",
                "key_delete",
                "codes",
                "lock_time",
                "lock_type",
                "door",
            ],
        )

    async def _sections(self, *paths: str) -> dict[str, Any]:
        """Current values. Sections the firmware lacks are left out."""
        if (client := self._client) is None:
            raise BasipError("not loaded")
        found = {}
        for path in paths:
            if (section := await client.read(path)) is not None:
                found[path] = section
        if not found:
            raise BasipError("no such settings")
        return found

    async def _label(self, step: str, field: str) -> str:
        texts = await async_get_translations(
            self.hass, self.hass.config.language, "options", {DOMAIN}
        )
        return texts.get(f"component.{DOMAIN}.options.step.{step}.data.{field}", field)

    async def _confirm(
        self, step: str, changes: list[tuple[str, Any, Any]], writes: list
    ) -> ConfigFlowResult:
        """Show what will change. A secret is given as (field, None, None)."""
        if not writes:
            return self.async_abort(reason="unchanged")
        lines = []
        for field, old, new in changes:
            label = await self._label(step, field)
            lines.append(
                f"- {label}: ••••" if new is None else f"- {label}: {old} → {new}"
            )
        self._changes, self._pending = "\n".join(lines), writes
        return await self.async_step_access_confirm()

    async def async_step_access_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return self.async_show_menu(
            step_id="access_confirm",
            menu_options=["access_cancel", "access_apply"],
            description_placeholders={"changes": self._changes},
        )

    async def async_step_access_cancel(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        self._pending = []
        return self.async_abort(reason="access_cancelled")

    async def async_step_access_apply(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        writes, self._pending = self._pending, []
        done = 0
        try:
            for write in writes:
                await write()
                done += 1
        except BasipError:
            return self.async_abort(
                reason="access_failed",
                description_placeholders={"done": str(done), "all": str(len(writes))},
            )
        return self.async_abort(reason="access_saved")

    def _show(
        self, step: str, fields: dict, values: dict[str, Any], errors: dict
    ) -> ConfigFlowResult:
        return self.async_show_form(
            step_id=step,
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(fields), {k: v for k, v in values.items() if v is not None}
            ),
            errors=errors,
        )

    # --- lock ---

    async def async_step_lock_time(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        places = {
            f"{name}_{n}": (f"{LOCK}/{name}/{n}", f"lock_{name}", low, high)
            for n in LOCKS
            for name, low, high in (("timeout", 1, 40), ("delay", 0, 9))
        }
        if user_input is None:
            try:
                self._read = await self._sections(*[p for p, *_ in places.values()])
            except BasipError:
                return self.async_abort(reason="no_access_setting")
        old = {
            field: self._read.get(path, {}).get(key)
            for field, (path, key, *_) in places.items()
        }
        if user_input is None:
            return self._show(
                "lock_time",
                {
                    vol.Optional(field): _box(low, high)
                    for field, (path, _, low, high) in places.items()
                    if path in self._read
                },
                old,
                {},
            )
        changes, writes = [], []
        for field, new in user_input.items():
            path, key, *_ = places[field]
            if new != old[field]:
                changes.append((field, old[field], new))
                writes.append(
                    lambda path=path, body={key: new}: self._client.write(path, body)
                )
        return await self._confirm("lock_time", changes, writes)

    async def async_step_lock_type(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        path = f"{LOCK}/type"
        if user_input is None:
            try:
                self._read = await self._sections(path)
            except BasipError:
                return self.async_abort(reason="no_access_setting")
        locks = {x["lock_number"]: x for x in self._read[path].get("locks", [])}
        old = {f"type_{n}": x.get("type") for n, x in locks.items()}
        if user_input is None:
            return self._show(
                "lock_type",
                {vol.Required(field): _list(LOCK_TYPES, "lock_type") for field in old},
                old,
                {},
            )
        changes = [
            (field, old[field], new)
            for field, new in user_input.items()
            if new != old[field]
        ]
        # Both locks are always sent together.
        body = {
            "locks": [
                {**x, "type": user_input.get(f"type_{n}", x.get("type"))}
                for n, x in locks.items()
            ]
        }
        writes = [lambda: self._client.write(path, body)] if changes else []
        return await self._confirm("lock_type", changes, writes)

    # --- door: exit button, sensor, opening without SIP ---

    async def async_step_door(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        places = {
            "exit_button": (EXIT_BUTTON, "enable", bool),
            "unlock_no_sip": (REG_FAIL, "is_unlock", bool),
            "unlock_after": (REG_FAIL, "fail_time", _box(20, 240)),
            "sensor": (DOOR, "enable", bool),
            "sensor_mode": (DOOR, "mode", None),
            "open_delay": (DOOR, "opening_delay", _box(0, 86400)),
            "repeat": (DOOR, "repeating_message_enable", bool),
            "repeat_delay": (DOOR, "repeating_message_delay", _box(5, 86400)),
        }
        if user_input is None:
            try:
                self._read = await self._sections(EXIT_BUTTON, REG_FAIL, DOOR)
            except BasipError:
                return self.async_abort(reason="no_access_setting")
        old = {
            field: self._read.get(path, {}).get(key)
            for field, (path, key, _) in places.items()
        }
        if user_input is None:
            modes = self._read.get(DOOR, {}).get("available_modes") or []
            fields = {
                vol.Optional(field): kind or _list(modes, "sensor_mode")
                for field, (path, _, kind) in places.items()
                if old[field] is not None and (kind or modes)
            }
            return self._show("door", fields, old, {})
        changes, bodies = [], {}
        for field, new in user_input.items():
            path, key, _ = places[field]
            if new == old[field]:
                continue
            changes.append((field, old[field], new))
            if path not in bodies:
                bodies[path] = {
                    k: v for k, v in self._read[path].items() if k != "available_modes"
                }
            bodies[path][key] = new
        writes = [
            lambda path=path, body=body: self._client.write(path, body)
            for path, body in bodies.items()
        ]
        return await self._confirm("door", changes, writes)

    # --- codes ---

    async def async_step_codes(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Empty fields keep the saved codes."""
        dtmf = {f"dtmf_{n}": f"{LOCK}/dtmf/{n}" for n in (*LOCKS, 0)}
        if user_input is None:
            try:
                self._read = await self._sections(*dtmf.values(), MASTER, INPUT_CODE)
            except BasipError:
                return self.async_abort(reason="no_access_setting")
        entry = self._read.get(INPUT_CODE)
        enabled = bool(entry and entry.get("input_code_enable"))
        errors = {}
        if user_input is not None:
            master = user_input.get("master_card", "").strip()
            code = user_input.get("input_code", "").strip()
            enable = user_input.get("input_code_enable", enabled)
            if master and not re.fullmatch(r"[A-Za-z0-9]{1,10}", master):
                errors["master_card"] = "bad_number"
            if code and not re.fullmatch(r"\d{4,8}", code):
                errors["input_code"] = "bad_number"
            if enable and not enabled and not code and not (entry or {}).get("input_code_number"):
                errors["input_code"] = "bad_number"
            for field in dtmf:
                if (value := user_input.get(field, "")) and not re.fullmatch(
                    r"[0-9*#]{1,4}", value
                ):
                    errors[field] = "bad_number"
            if not errors:
                changes, writes = [], []
                for field, path in dtmf.items():
                    if value := user_input.get(field):
                        changes.append((field, None, None))
                        writes.append(
                            lambda path=path, value=value: self._client.write(
                                path, {"dtmf_code": value}
                            )
                        )
                if master:
                    changes.append(("master_card", None, None))
                    writes.append(
                        lambda: self._client.write(MASTER, {"master_card": master})
                    )
                if entry is not None and (code or enable != enabled):
                    if enable != enabled:
                        changes.append(("input_code_enable", enabled, enable))
                    if code:
                        changes.append(("input_code", None, None))
                    body = {
                        "input_code_enable": enable,
                        "input_code_number": code or entry.get("input_code_number"),
                    }
                    writes.append(lambda: self._client.write(INPUT_CODE, body))
                return await self._confirm("codes", changes, writes)
        fields: dict = {
            vol.Optional(field): SECRET
            for field, path in dtmf.items()
            if path in self._read
        }
        if MASTER in self._read:
            fields[vol.Optional("master_card")] = SECRET
        if entry is not None:
            fields[vol.Required("input_code_enable", default=enabled)] = bool
            fields[vol.Optional("input_code")] = SECRET
        # Codes are never put back into a form.
        return self._show("codes", fields, {}, errors)

    # --- keys ---

    async def async_step_key_add(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors = {}
        if user_input is not None:
            body = key_body(user_input)
            if isinstance(body, str):
                errors["base"] = body
            else:
                label = key_label(body)
                self._changes = f"- {label}"
                self._pending = [lambda: self._client.add(KEYS, body)]
                return await self.async_step_access_confirm()
        fields = {
            vol.Required("name"): str,
            vol.Required("owner", default="guest"): _list(OWNERS, "owner"),
            vol.Required("identifier_type", default="code"): _list(
                KEY_TYPES, "identifier_type"
            ),
            vol.Required("number"): SECRET,
            vol.Required("lock", default="first"): _list(KEY_LOCKS, "key_lock"),
            vol.Optional("valid_from"): MOMENT,
            vol.Optional("valid_to"): MOMENT,
            vol.Optional("max_passes"): _box(1, 99999),
        }
        kept = {k: v for k, v in (user_input or {}).items() if k != "number"}
        return self._show("key_add", fields, kept, errors)

    async def async_step_key_delete(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            uid = user_input["key"]
            self._changes = f"- {self._keys[uid]}"
            self._pending = [lambda: self._client.delete(f"{KEYS}/item/{int(uid)}")]
            return await self.async_step_access_confirm()
        if (client := self._client) is None:
            return self.async_abort(reason="not_loaded")
        try:
            items = await list_keys(client)
        except BasipError:
            return self.async_abort(reason="no_access_setting")
        self._keys = {
            str(x["identifier_uid"]): key_label(x)
            for x in items
            if x.get("identifier_uid") is not None
        }
        if not self._keys:
            return self.async_abort(reason="no_keys")
        options = [
            sel.SelectOptionDict(value=uid, label=label)
            for uid, label in self._keys.items()
        ]
        return self._show(
            "key_delete",
            {
                vol.Required("key"): sel.SelectSelector(
                    sel.SelectSelectorConfig(
                        options=options, mode=sel.SelectSelectorMode.LIST
                    )
                )
            },
            {},
            {},
        )
