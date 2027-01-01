import json

from .test_ha import add_panel, hosts, open_panel, panel  # noqa: F401

SECTIONS = {
    "access/general/lock/timeout/1": {"lock_timeout": 5},
    "access/general/lock/delay/1": {"lock_delay": 0},
    "access/general/lock/type": {"locks": [
        {"lock_number": 1, "type": "electromagnetic", "pulse_on": 1, "pulse_off": 1},
        {"lock_number": 2, "type": "electromagnetic", "pulse_on": 2, "pulse_off": 2}]},
    "access/exit/button/toggle": {"enable": True},
    "access/door/sensor": {"enable": False, "mode": "door_sensor", "opening_delay": 30,
                           "repeating_message_enable": False, "repeating_message_delay": 60,
                           "available_modes": ["door_sensor", "enter_button"]},
    "access/general/lock/dtmf/1": {"dtmf_code": "1234"},
    "access/general/unlock/card/master": {"master_card": "SECRETCARD"},
    "access/general/unlock/input/code": {"input_code_enable": False, "input_code_number": "778899"},
    "access/identifier/items": {"list_items": [
        {"identifier_uid": 3, "identifier_owner": {"name": "Guest", "type": "guest"},
         "identifier_type": "inputCode", "identifier_number": "445566", "lock": "first"}],
        "list_option": {"pagination": {"total_pages": 1}}},
}


async def setup(hass, panel):
    panel.sections.update(SECTIONS)
    entry = (await add_panel(hass, panel))["result"]
    await hass.async_block_till_done()
    panel.posts.clear()

    async def open_(step):
        flow = await open_panel(hass, entry, "access")
        return await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": step})

    send = hass.config_entries.options.async_configure
    return open_, send


def apply(send, flow, step="access_apply"):
    assert flow["step_id"] == "access_confirm", flow
    assert flow["menu_options"][0] == "access_cancel"
    return send(flow["flow_id"], {"next_step_id": step})


def hidden(flow):
    text = str(flow.get("description_placeholders")) + str(
        [getattr(k, "description", None) for k in getattr(flow.get("data_schema"), "schema", {})])
    return not any(x in text for x in ("1234", "SECRETCARD", "778899", "445566", "654321", "4321"))


async def test_codes(hass, panel):
    open_, send = await setup(hass, panel)
    flow = await open_("codes")
    assert hidden(flow)
    res = await send(flow["flow_id"], {"input_code_enable": False, "dtmf_1": "12ab"})
    assert res["errors"] == {"dtmf_1": "bad_number"} and hidden(res)
    assert (await send(flow["flow_id"], {"input_code_enable": False}))["reason"] == "unchanged"
    flow = await open_("codes")
    res = await send(flow["flow_id"], {"input_code_enable": True, "dtmf_1": "4321", "input_code": "654321"})
    assert hidden(res) and not panel.posts
    assert (await apply(send, res, "access_cancel"))["reason"] == "access_cancelled" and not panel.posts
    flow = await open_("codes")
    res = await send(flow["flow_id"], {"input_code_enable": True, "dtmf_1": "4321", "input_code": "654321"})
    assert (await apply(send, res))["reason"] == "access_saved"
    assert dict(panel.posts) == {
        "access/general/lock/dtmf/1": {"dtmf_code": "4321"},
        "access/general/unlock/input/code": {"input_code_enable": True, "input_code_number": "654321"}}


async def test_lock_and_door(hass, panel):
    open_, send = await setup(hass, panel)
    flow = await open_("lock_time")
    res = await send(flow["flow_id"], {"timeout_1": 7, "delay_1": 0})
    await apply(send, res)
    flow = await open_("lock_type")
    res = await send(flow["flow_id"], {"type_1": "electromechanical", "type_2": "electromagnetic"})
    await apply(send, res)
    flow = await open_("door")
    res = await send(flow["flow_id"], {"exit_button": True, "sensor": True, "sensor_mode": "door_sensor",
                                       "open_delay": 30, "repeat": False, "repeat_delay": 60})
    await apply(send, res)
    posts = dict(panel.posts)
    assert posts["access/general/lock/timeout/1"] == {"lock_timeout": 7}
    assert [x["type"] for x in posts["access/general/lock/type"]["locks"]] == ["electromechanical", "electromagnetic"]
    assert posts["access/door/sensor"]["enable"] is True and "available_modes" not in posts["access/door/sensor"]
    assert set(posts) == {"access/general/lock/timeout/1", "access/general/lock/type", "access/door/sensor"}


async def test_keys(hass, panel):
    open_, send = await setup(hass, panel)
    new = {"name": "Nanny", "owner": "guest", "identifier_type": "inputCode", "number": "12", "lock": "first"}
    flow = await open_("key_add")
    assert (await send(flow["flow_id"], new))["errors"] == {"base": "bad_number"}
    res = await send(flow["flow_id"], {**new, "number": "445566", "valid_to": "2099-01-01 10:00:00", "max_passes": 3})
    assert hidden(res)
    await apply(send, res)
    path, body = panel.posts[-1]
    assert path == "access/identifier" and body["identifier_number"] == "445566"
    assert body["valid"]["time"]["is_permanent"] is False and body["valid"]["passes"]["max_passes"] == 3
    flow = await open_("key_delete")
    assert "445566" not in str(flow["data_schema"].schema)
    await apply(send, await send(flow["flow_id"], {"key": "3"}))
    assert panel.posts[-1][0] == "access/identifier/item/3"
