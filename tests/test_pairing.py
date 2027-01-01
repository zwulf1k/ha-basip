import asyncio
import io
import json
import math
from pathlib import Path
import struct
import wave

import pytest

from custom_components.basip import config_flow, pairing
from custom_components.basip.const import TYPE_MONITOR
from custom_components.basip.coordinator import call_outcome

from .test_ha import add_panel, hosts, monitor, open_panel, panel  # noqa: F401

ROOM = {"building": 1, "unit": 2, "floor": 3, "family": 4, "device_code": 0, "sync": "x"}
BAD, GOOD = "a" * 32, "b" * 32
HERE = {"current_panel_mode": "Apartment", "building": 1, "unit": 2, "floor": 3, "apartment": 4, "device": 1}


async def add_monitor(hass, monitor, password=True):
    flow = await hass.config_entries.flow.async_init("basip", context={"source": "user"})
    flow = await hass.config_entries.flow.async_configure(flow["flow_id"], {"host": monitor.host})
    entry = (await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"caller_name": "x", "open_codes": "#"}))["result"]
    await hass.async_block_till_done()
    if password:
        hass.config_entries.async_update_entry(entry, data={**entry.data, "username": "admin", "password": "secret"})
        await hass.async_block_till_done()
        assert await hass.config_entries.async_reload(entry.entry_id)
    return entry


async def start(hass, panel, monitor, mode, password=True):
    monitor.sections.update({"intercom/room": ROOM, "sip/status": {"sip_status": "OFFLINE"}})
    panel.sections["device/mode/current"] = mode
    await add_monitor(hass, monitor, password)
    entry = (await add_panel(hass, panel))["result"]
    await hass.async_block_till_done()
    return entry


def pick(hass, flow, step):
    return hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": step})


async def review(hass, entry):
    flow = await open_panel(hass, entry, "pair")
    monitor = hass.config_entries.async_entries("basip")[0]
    assert monitor.data["device_type"] == TYPE_MONITOR
    return await hass.config_entries.options.async_configure(flow["flow_id"], {"monitor": monitor.entry_id})


async def press(hass, entry, panel, flow):
    """Посетитель нажал кнопку, пока мастер ждёт."""
    assert flow["type"] == "progress"
    panel.add(500, "outgoing_call")
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    return await hass.config_entries.options.async_configure(flow["flow_id"])


async def test_working_pair_is_not_touched(hass, panel, monitor):
    entry = await start(hass, panel, monitor, HERE)
    panel.posts.clear()
    flow = await review(hass, entry)
    assert flow["step_id"] == "pair_same" and flow["menu_options"] == ["pair_button"]
    flow = await press(hass, entry, panel, await pick(hass, flow, "pair_button"))
    assert flow["step_id"] == "pair_rang" and "pair_undo" not in flow["menu_options"]
    assert (await pick(hass, flow, "pair_done"))["reason"] == "pair_done"
    assert not panel.posts and not monitor.posts and entry.options == {}


@pytest.mark.parametrize("old", [
    {**HERE, "apartment": 9, "device": 2},
    {"current_panel_mode": "Unit", "building": 7, "unit": 1, "device": 1},
    {"current_panel_mode": "Wall", "no_unit": True, "device": 5}])
async def test_pair_and_undo(hass, panel, monitor, monkeypatch, old):
    monkeypatch.setattr(config_flow, "BUTTON_WAIT", 0.1)
    entry = await start(hass, panel, monitor, old)
    flow = await review(hass, entry)
    assert flow["step_id"] == ("pair_differs" if "floor" in old else "pair_shared")
    assert flow["description_placeholders"]["monitor_address"] == "1-2-3-4"
    flow = await pick(hass, flow, "pair_write")
    assert panel.sections["device/mode/current"] == {**HERE, "device": old["device"] if "floor" in old else 1}
    await asyncio.sleep(0.2)
    await hass.async_block_till_done()
    flow = await hass.config_entries.options.async_configure(flow["flow_id"])
    assert flow["step_id"] == "pair_silent"
    assert (await pick(hass, flow, "pair_undo"))["reason"] == "pair_undone"
    assert panel.sections["device/mode/current"] == old and not monitor.posts


async def test_pair_problems(hass, panel, monitor):
    entry = await start(hass, panel, monitor, {**HERE, "apartment": 9}, password=False)
    assert (await review(hass, entry))["errors"] == {"base": "monitor_login"}
    await hass.config_entries.async_remove(hass.config_entries.async_entries("basip")[0].entry_id)
    assert (await open_panel(hass, entry, "pair"))["reason"] == "no_monitor"


async def test_rejected_address(hass, panel, monitor):
    entry = await start(hass, panel, monitor, {**HERE, "apartment": 9})
    flow = await review(hass, entry)
    panel.stuck = True
    assert (await pick(hass, flow, "pair_write"))["reason"] == "pair_broken"


@pytest.fixture
def upload(monkeypatch, tmp_path):
    from contextlib import contextmanager

    @contextmanager
    def given(hass, name):
        yield tmp_path / {BAD: "bad", GOOD: "good"}[name]

    monkeypatch.setattr(config_flow, "process_uploaded_file", given)
    with wave.open(str(tmp_path / "good"), "wb") as out:
        out.setparams((2, 2, 44100, 0, "NONE", ""))
        out.writeframes(b"".join(struct.pack("<hh", *[int(9000 * math.sin(i / 9))] * 2) for i in range(44100 * 12)))
    (tmp_path / "bad").write_bytes(b"#EXTM3U\nhttp://127.0.0.1/x\n")


async def test_sound(hass, panel, upload):
    path = "advanced/notification/call-start/sound"
    panel.sections[path] = {"status": False, "file": {"is_uploaded": False, "name": "", "url": ""}}
    entry = (await add_panel(hass, panel))["result"]
    await hass.async_block_till_done()

    async def save(**data):
        flow = await open_panel(hass, entry, "sound")
        return await hass.config_entries.options.async_configure(
            flow["flow_id"], {"sound": "call_start", "factory": False, **data})

    assert (await save())["errors"] == {"base": "no_file"}
    assert (await save(file=BAD))["errors"] == {"base": "not_audio"} and not panel.files
    assert (await save(file=GOOD))["reason"] == "sound_saved"
    with wave.open(io.BytesIO(panel.files[path])) as got:
        assert got.getparams()[:3] == (1, 2, 8000) and got.getnframes() == 80000
    assert (path, {"status": True}) in panel.posts
    panel.sections[path]["file"] = {"is_uploaded": True}
    assert (await save(factory=True))["reason"] == "sound_restored" and not panel.files


ACCOUNT = {"proxy": "sip:old", "realm": "old", "outbound": "", "user": "door", "user_id": "",
           "transport": "udp", "registration_interval": 60, "stun": {"ip": "", "port": 3478}}
TYPED = {"enabled": True, "proxy": "pbx.local:5070", "user": "101", "transport": "tcp", "registration_interval": 90}


@pytest.mark.parametrize("shown", [None, "oldpass"])
async def test_sip(hass, panel, monkeypatch, shown):
    async def no_wait(client, seconds=0, real=pairing.sip_registered):
        return await real(client, 0)

    monkeypatch.setattr(pairing, "sip_registered", no_wait)
    account = {**ACCOUNT, **({"password": shown} if shown else {})}
    panel.sections.update({"device/sip/settings": account, "device/sip/enable": {"sip_enable": False},
                           "sip/status": {"sip_status": "ERROR"}})
    entry = (await add_panel(hass, panel))["result"]
    await hass.async_block_till_done()
    flow = await open_panel(hass, entry, "sip")
    assert "oldpass" not in str([k.description for k in flow["data_schema"].schema])
    send = lambda data: hass.config_entries.options.async_configure(flow["flow_id"], data)
    assert (await send({**TYPED, "password": "123"}))["errors"] == {"password": "password_length"}
    res = await send({**TYPED, "password": "newpass"})
    saved = dict(panel.posts[-2:])
    assert saved["device/sip/settings"] == {
        **ACCOUNT, "proxy": "sip:pbx.local:5070", "realm": "pbx.local", "user": "101", "password": "newpass",
        "transport": "tcp", "registration_interval": 90}
    assert saved["device/sip/enable"] == {"sip_enable": True}
    assert res["step_id"] == "sip_failed"
    res = await pick(hass, flow, "sip_undo")
    assert res["reason"] == ("sip_undone" if shown else "sip_undone_password")
    assert dict(panel.posts[-2:]) == {
        "device/sip/settings": {**ACCOUNT, "password": shown or "dummy_password_web"},
        "device/sip/enable": {"sip_enable": False}}
    panel.sections["sip/status"] = {"sip_status": "OK"}
    flow = await open_panel(hass, entry, "sip")
    assert (await send(TYPED))["reason"] == "sip_saved"


def row(stamp, key, info=None):
    return {"timestamp": stamp, "name": {"key": key}, "info": info}


def test_outcome():
    assert call_outcome([]) is None
    assert call_outcome([row(5, "outgoing_call_web")]) is None
    assert call_outcome([row(5, "outgoing_call")]) == "ringing"
    assert call_outcome([row(5, "outgoing_call", {"text": "answered_true"})]) == "answered"
    assert call_outcome([row(7, "outgoing_call_missed"), row(5, "outgoing_call")]) == "missed"
    assert call_outcome([row(9, "outgoing_call"), row(7, "answered_true")]) == "ringing"


async def test_last_call(hass, panel, monkeypatch):
    from custom_components.basip import coordinator

    entry = (await add_panel(hass, panel))["result"]
    await hass.async_block_till_done()
    sensor = next(e for e in hass.states.async_entity_ids("sensor") if "last_call" in e)

    async def state():
        await entry.runtime_data.async_refresh()
        return hass.states.get(sensor).state

    assert await state() == "unknown"
    panel.add(10, "outgoing_call")
    assert await state() == "ringing"
    panel.add(11, "answered_true")
    assert await state() == "answered"
    panel.add(20, "outgoing_call")
    assert await state() == "ringing"
    monkeypatch.setattr(coordinator, "SAME_CALL", -1)
    assert await state() == "finished"


def test_translations():
    """Оба языка описывают одни и те же шаги и ответы."""
    def keys(x, at=""):
        return {at} | {k for n, v in x.items() for k in keys(v, f"{at}.{n}")} if isinstance(x, dict) else {at}

    folder = Path(config_flow.__file__).parent / "translations"
    en, ru = (json.loads((folder / f"{x}.json").read_text()) for x in ("en", "ru"))
    assert keys(en) == keys(ru)


NET = {"dhcp": True, "ip_address": "192.168.1.7", "mask": "255.255.255.0", "gateway": "192.168.1.1", "dns": "192.168.1.1"}


def test_check_network():
    assert pairing.check_network(NET)["ip_address"] == "192.168.1.7"
    for bad in ({"gateway": "10.0.0.1"}, {"ip_address": "192.168.1.255"}, {"mask": "x"}, {"gateway": "192.168.1.7"}):
        assert pairing.check_network({**NET, **bad}) is None


async def test_network(hass, panel, monkeypatch):
    monkeypatch.setattr(config_flow, "NETWORK_PAUSE", 0)
    panel.sections.update({"network/settings": NET, "device/uptime": {"uptime_millis": 3600000}})
    entry = (await add_panel(hass, panel))["result"]
    await hass.async_block_till_done()
    states = {e: hass.states.get(e).state for e in hass.states.async_entity_ids("sensor")}
    assert next(v for e, v in states.items() if e.endswith("ip_address")) == "192.168.1.7"
    assert next(v for e, v in states.items() if e.endswith("started")) not in ("unknown", "unavailable")
    panel.posts.clear()

    async def go():
        flow = await open_panel(hass, entry, "network")
        return await hass.config_entries.options.async_configure(flow["flow_id"], {**NET, "dhcp": False})

    flow = await go()
    assert flow["step_id"] == "network_static" and not panel.posts
    assert (await pick(hass, flow, "network_cancel"))["reason"] == "network_cancelled" and not panel.posts
    # The new address is not the one of the fake panel.
    monkeypatch.setattr(config_flow, "NETWORK_TRIES", 1)

    async def found(self, host):
        return host.startswith("192.168.1.7")

    monkeypatch.setattr(config_flow.BasipOptionsFlow, "_found", found)
    res = await pick(hass, await go(), "network_apply")
    assert res["reason"] == "network_saved" and entry.data["host"].startswith("192.168.1.7")
    assert panel.posts[0][0] == "network/settings/static" and panel.posts[0][1]["ip_address"] == "192.168.1.7"
    await hass.async_block_till_done()


async def test_monitor_network(hass, monitor):
    monitor.sections.update({"network/settings": {**NET, "ip_address": "192.168.1.8"}, "sip/status": {"sip_status": "OK"}})
    await add_monitor(hass, monitor)
    await hass.async_block_till_done()
    assert any(hass.states.get(e).state == "192.168.1.8" for e in hass.states.async_entity_ids("sensor"))
