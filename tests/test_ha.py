import asyncio

import pytest
from homeassistant import config_entries
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from pytest_homeassistant_custom_component.common import async_mock_service

from custom_components.basip import bridge as bridge_mod, config_flow
import custom_components.basip as basip
from custom_components.basip.api import MONITOR_BASES, BasipClient, BasipError
from custom_components.basip.rtsp import probe
from custom_components.basip.camera import rtsp_url

from .fakes import MONITOR_INFO, PANEL_INFO, FakeMonitor, FakePanel


@pytest.fixture
async def panel():
    fake = FakePanel(PANEL_INFO)
    await fake.start()
    yield fake
    await fake.runner.cleanup()


@pytest.fixture
async def monitor():
    fake = FakePanel(MONITOR_INFO)
    await fake.start()
    yield fake
    await fake.runner.cleanup()


@pytest.fixture(autouse=True)
def hosts(monkeypatch):
    import re
    monkeypatch.setattr(config_flow, "HOST_RE", re.compile(r"^[\w.:-]+$"))
    # В тесте в адресе панели есть порт HTTP, у видео свой.
    for mod in (basip, config_flow):
        monkeypatch.setattr(mod, "probe", lambda host, *a: probe(host.partition(":")[0], *a))


async def add_panel(hass, panel, password="secret"):
    flow = await hass.config_entries.flow.async_init("basip", context={"source": "user"})
    flow = await hass.config_entries.flow.async_configure(flow["flow_id"], {"host": panel.host})
    assert flow["step_id"] == "login", flow
    return await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"username": "admin", "password": password})


async def test_panel(hass, panel):
    panel.add(100, "outgoing_call")
    res = await add_panel(hass, panel)
    await hass.async_block_till_done()
    assert res["type"] == "create_entry" and res["title"] == "bas-IP AV-03D"
    entry = res["result"]
    assert entry.state is config_entries.ConfigEntryState.LOADED
    ids = {e.split(".")[0]: e for e in hass.states.async_entity_ids()
           if "bas_ip" in e and not hass.states.get(e).attributes.get("friendly_name", "").endswith("Door")}
    assert set(ids) == {"button", "camera", "event"}, ids
    # Старый вызов из журнала не звонит.
    assert hass.states.get(ids["event"]).state == "unknown"
    coord = entry.runtime_data
    panel.add(101, "lock_was_opened_by_exit_btn")
    await coord.async_refresh()
    assert hass.states.get(ids["event"]).state == "unknown"
    panel.add(101, "outgoing_call")
    await coord.async_refresh()
    first = hass.states.get(ids["event"]).state
    assert first != "unknown"
    await coord.async_refresh()
    assert hass.states.get(ids["event"]).state == first
    # Токен протух: вход повторяется, дверь открывается один раз.
    panel.token = "expired"
    await hass.services.async_call("button", "press", {"entity_id": ids["button"]}, blocking=True)
    assert panel.opened == ["1"]
    assert rtsp_url(entry.runtime_data.rtsp).startswith("rtsp://admin:secret@127.0.0.1")
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_wrong_password_tries_once(hass, panel):
    res = await add_panel(hass, panel, "nope")
    assert res["errors"] == {"base": "invalid_auth"} and panel.logins == 1


async def test_password_changed(hass, panel):
    entry = (await add_panel(hass, panel))["result"]
    await hass.async_block_till_done()
    panel.password, panel.token, panel.logins = "new", None, 0
    for _ in range(4):
        await entry.runtime_data.async_refresh()
    assert panel.logins == 1
    flows = [f for f in hass.config_entries.flow.async_progress() if f["context"]["source"] == "reauth"]
    assert len(flows) == 1
    res = await hass.config_entries.flow.async_configure(
        flows[0]["flow_id"], {"username": "admin", "password": "new"})
    assert res["reason"] == "reauth_successful"
    await hass.async_block_till_done()


async def test_offline(hass, panel):
    entry = (await add_panel(hass, panel))["result"]
    await hass.async_block_till_done()
    await panel.runner.cleanup()
    await entry.runtime_data.async_refresh()
    button = hass.states.async_entity_ids("button")[0]
    assert hass.states.get(button).state == "unavailable"
    with pytest.raises(BasipError):
        await entry.runtime_data.client.open_lock(1)


async def wait_idle(bridge):
    for _ in range(100):
        await asyncio.sleep(0.05)
        if bridge.state == "idle":
            return
    raise AssertionError(bridge.state)


@pytest.mark.parametrize(("skip", "opens"), [("off", 1), ("on", 0)])
async def test_bridge(hass, monitor, monkeypatch, skip, opens):
    phone = FakeMonitor()
    await phone.start()
    real = bridge_mod.SipCall
    monkeypatch.setattr(bridge_mod, "SipCall",
                        lambda host, *a: real("127.0.0.1", *a, port=phone.port))
    hass.states.async_set("binary_sensor.gate_call", "off")
    hass.states.async_set("switch.gate_auto_open", skip)
    flow = await hass.config_entries.flow.async_init("basip", context={"source": "user"})
    flow = await hass.config_entries.flow.async_configure(flow["flow_id"], {"host": monitor.host})
    assert flow["step_id"] == "bridge"
    res = await hass.config_entries.flow.async_configure(flow["flow_id"], {
        "call_entity": "binary_sensor.gate_call", "open_entity": "button.gate_but_door_open",
        "skip_entities": ["switch.gate_auto_open"], "caller_name": "Подъезд", "open_codes": "#, 0"})
    await hass.async_block_till_done()
    br = res["result"].runtime_data
    pressed = async_mock_service(hass, "button", "press")
    # Восстановление связи с домофоном не должно звонить.
    hass.states.async_set("binary_sensor.gate_call", "unavailable")
    hass.states.async_set("binary_sensor.gate_call", "on")
    await hass.async_block_till_done()
    assert br.state == "idle"
    hass.states.async_set("binary_sensor.gate_call", "off")
    hass.states.async_set("binary_sensor.gate_call", "on")
    await hass.async_block_till_done()
    await wait_idle(br)
    assert len([p for p in pressed if p.data["entity_id"] == "button.gate_but_door_open"]) == opens
    if opens:
        assert br.last_result == "opened"
        # Пробный вызов звонит, но дверь не открывает.
        br.ring(can_open=False)
        await asyncio.sleep(0.05)
        await wait_idle(br)
        assert len(pressed) == 1 and br.last_result == "opened"
    phone.close()
    assert await hass.config_entries.async_unload(res["result"].entry_id)


SECTIONS = {
    "main/dnd": {"enable_dnd_mode_schedule": False, "enable_silent_mode_schedule": True,
                 "dnd_time_from": "22:00", "dnd_time_to": "07:30",
                 "silence_time_from": "23:00", "silence_time_to": "08:00"},
    "intercom/advanced": {"camera": True, "auto_pickup": False, "auto_answer": False,
                          "auto_hung_up_after_dtmf": True, "protect_unlock": False,
                          "hooter": {"enable": False, "timeout": 5}},
    "advanced/announcement": {"enable": False, "url": "", "timeout": 10},
    "advanced/standby": {"enable": True, "mode": "clock", "photo_frame": {}},
    "language": {"current_language": "Russian", "all_supported_languages": ["Russian", "English"]},
    "sip/status": {"sip_status": "OFFLINE"},
}


async def add_monitor(hass, monitor, password="secret"):
    monitor.sections = {k: dict(v) for k, v in SECTIONS.items()}
    flow = await hass.config_entries.flow.async_init("basip", context={"source": "user"})
    flow = await hass.config_entries.flow.async_configure(flow["flow_id"], {"host": monitor.host})
    flow = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"caller_name": "Подъезд", "open_codes": "#"})
    entry = flow["result"]
    await hass.async_block_till_done()
    assert monitor.logins == 0 and entry.runtime_data.settings is None
    flow = await hass.config_entries.flow.async_init(
        "basip", context={"source": "reconfigure", "entry_id": entry.entry_id})
    res = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"username": "admin", "password": password})
    await hass.async_block_till_done()
    return entry, res


async def test_monitor_settings(hass, monitor):
    from homeassistant.helpers import entity_registry as er
    entry, res = await add_monitor(hass, monitor)
    assert res["reason"] == "reconfigure_successful", res
    reg = {e.unique_id.removeprefix("monitor-serial_"): e.entity_id
           for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)}
    assert "motion" not in reg and len(reg) == 25, reg
    state = lambda n: hass.states.get(reg[n]).state
    assert (state("dnd"), state("silent"), state("dnd_from"), state("sip_status"), state("hooter_delay"),
            state("standby_mode"), state("language")) == ("off", "on", "22:00:00", "offline", "5", "clock", "Russian")

    async def call(domain, service, name, **data):
        await hass.services.async_call(domain, service, {"entity_id": reg[name], **data}, blocking=True)
        return monitor.posts[-1]

    # Кто-то сменил время на самом мониторе: запись его не затирает.
    monitor.sections["main/dnd"]["dnd_time_to"] = "09:00"
    path, body = await call("switch", "turn_on", "dnd")
    assert path == "main/dnd" and body == {**SECTIONS["main/dnd"], "dnd_time_to": "09:00", "enable_dnd_mode_schedule": True}
    assert state("dnd") == "on"
    assert (await call("time", "set_value", "dnd_from", time="21:15:00"))[1]["dnd_time_from"] == "21:15"
    assert await call("switch", "turn_on", "hooter") == ("intercom/advanced/hooter", {"hooter": {"enable": True, "timeout": 5}})
    assert await call("switch", "turn_on", "auto_answer") == ("intercom/advanced/autoanswer", {"auto_answer": True})
    assert (await call("text", "set_value", "announcement_url", value="http://192.0.2.10:8123/x"))[1]["timeout"] == 10
    assert (await call("select", "select_option", "standby_mode", option="photo_frame"))[1]["mode"] == "photo_frame"
    assert await call("select", "select_option", "language", option="English") == ("language", {"language": "English"})
    path, body = await call("notify", "send_message", "message", message="Ужин", title="Кухня")
    assert path == "link/announcements" and body["body"] == "Ужин" and body["subject"] == "Кухня"
    await hass.services.async_call("button", "press", {"entity_id": reg["announcement_run"]}, blocking=True)
    assert monitor.runs == ["advanced/announcement/run"]
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_monitor_password(hass, monitor):
    entry, res = await add_monitor(hass, monitor, "nope")
    assert res["errors"] == {"base": "invalid_auth"} and monitor.logins == 1
    # Пароль сменили позже: вызовы работают, вход не повторяется.
    hass.config_entries.async_update_entry(entry, data={**entry.data, "username": "admin", "password": "old"})
    await hass.async_block_till_done()
    assert entry.state is config_entries.ConfigEntryState.LOADED and monitor.logins == 2
    for _ in range(3):
        await entry.runtime_data.settings.async_refresh()
    assert monitor.logins == 2


async def test_access_event(hass, panel):
    entry = (await add_panel(hass, panel))["result"]
    await hass.async_block_till_done()
    door = next(e for e in hass.states.async_entity_ids("event") if e.endswith(("dver", "door")))
    panel.add(200, "access_granted_by_valid_identifier")
    await entry.runtime_data.async_refresh()
    assert hass.states.get(door).attributes["event_type"] == "access_granted_by_valid_identifier"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_video_login(hass, panel, monkeypatch):
    from homeassistant.helpers import issue_registry as ir
    from custom_components.basip import camera as cam_mod
    from .fakes import FakeRtsp
    video = FakeRtsp()
    await video.start()
    monkeypatch.setattr(cam_mod, "DEFAULT_RTSP_PORT", video.port)
    entry = (await add_panel(hass, panel))["result"]
    await hass.async_block_till_done()
    cam = hass.states.async_entity_ids("camera")[0]
    issue = ("basip", f"video_login_{entry.entry_id}")
    # Пароль видео не подошёл: одна попытка, потока нет, есть подсказка.
    assert video.tries == 1 and hass.states.get(cam).attributes["video"] == "auth"
    assert hass.states.get(cam).attributes["supported_features"] == 0
    assert ir.async_get(hass).async_get_issue(*issue)

    async def save(**data):
        flow = await hass.config_entries.options.async_init(entry.entry_id)
        base = {"lock": 2, "rtsp_port": video.port, "rtsp_path": "ch01"}
        res = await hass.config_entries.options.async_configure(flow["flow_id"], {**base, **data})
        await hass.async_block_till_done()
        return res

    assert (await save(rtsp_username="video", rtsp_password="bad"))["errors"] == {"base": "video_auth"}
    assert (await save(rtsp_username="video", rtsp_password="cam"))["type"] == "create_entry"
    attrs = hass.states.get(cam).attributes
    assert (attrs["video"], attrs["video_codec"], attrs["audio_codec"]) == ("ok", "H264", "PCMU")
    assert attrs["supported_features"] == 2 and not ir.async_get(hass).async_get_issue(*issue)
    # Пустой пароль оставляет прежний, а форма его не показывает.
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    assert "cam" not in str([k.description for k in flow["data_schema"].schema])
    assert (await save(rtsp_username="video"))["type"] == "create_entry"
    assert entry.options["rtsp_password"] == "cam" and hass.states.get(cam).attributes["video"] == "ok"
    assert await hass.config_entries.async_unload(entry.entry_id)
    video.server.close()


async def start_video(hass, panel, monkeypatch, shown=None):
    from custom_components.basip import camera as cam_mod
    from .fakes import FakeRtsp
    panel.video, panel.shown = FakeRtsp(), shown
    await panel.video.start()
    monkeypatch.setattr(cam_mod, "DEFAULT_RTSP_PORT", panel.video.port)
    monkeypatch.setattr(config_flow, "VIDEO_PAUSE", 0)
    entry = (await add_panel(hass, panel))["result"]
    await hass.async_block_till_done()
    return entry, lambda: hass.states.get(hass.states.async_entity_ids("camera")[0]).attributes["video"]


async def test_video_login_from_panel(hass, panel, monkeypatch):
    entry, video = await start_video(hass, panel, monkeypatch, shown="cam")
    assert video() == "ok" and panel.video.tries == 2
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_new_video_login(hass, panel, monkeypatch):
    entry, video = await start_video(hass, panel, monkeypatch)
    assert video() == "auth"
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    res = await hass.config_entries.options.async_configure(flow["flow_id"], {
        "new_video_login": True, "lock": 1, "rtsp_port": panel.video.port, "rtsp_path": "ch01"})
    await hass.async_block_till_done()
    assert res["type"] == "create_entry" and video() == "ok"
    assert panel.video.user == "video" and len(panel.video.password) == 18
    assert "new_video_login" not in entry.options
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_new_video_login_strict_rules(hass, panel, monkeypatch):
    """Прошивка 3.14 требует знак в пароле видео."""
    panel.video_rule = r"(?=.*[a-z])(?=.*[A-Z])(?=.*\d)(?=.*[-!_]).{8,32}"
    entry, video = await start_video(hass, panel, monkeypatch)
    user, password = await entry.runtime_data.client.new_video_login()
    assert password == panel.video.password and password.endswith("-")
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_https_redirect(hass, monitor, tmp_path):
    """Прошивка 6.0 перенаправляет на HTTPS. Пароль и токен по HTTP больше не идут."""
    monitor.info = {**MONITOR_INFO, "firmware_version": "6.0.0", "api_version": "1.9.0"}
    monitor.sections = {"sip/status": {"status": "offline"}}
    await monitor.secure(tmp_path)
    client = BasipClient(async_get_clientsession(hass), monitor.host, "admin", "secret", MONITOR_BASES)
    assert (await client.info())["firmware_version"] == "6.0.0"
    assert await client.read("/sip/status") == {"status": "offline"}
    await client.write("/main/dnd", {"a": 1})
    assert monitor.posts == [("main/dnd", {"a": 1})] and monitor.plain == ["/api/info"]
    await monitor.front.cleanup()


async def test_foreign_redirect(hass, monitor, tmp_path):
    monitor.to = "localhost"
    await monitor.secure(tmp_path)
    client = BasipClient(async_get_clientsession(hass), monitor.host, "admin", "secret", MONITOR_BASES)
    with pytest.raises(BasipError):
        await client.info()
    await monitor.front.cleanup()


async def test_firmware_updated(hass, panel):
    """После обновления панель настраивается заново и показывает новую версию."""
    entry = (await add_panel(hass, panel))["result"]
    await hass.async_block_till_done()
    first = entry.runtime_data
    token, panel.ok = panel.ok, lambda req: False
    await first.async_refresh()
    panel.ok = token
    panel.info = {**PANEL_INFO, "firmware_version": "3.14.2"}
    first.client._rejected = False
    first.last_update_success = False
    await first.async_refresh()
    await hass.async_block_till_done()
    assert entry.runtime_data is not first
    device = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)[0]
    assert device.sw_version == "3.14.2"
    assert await hass.config_entries.async_unload(entry.entry_id)
