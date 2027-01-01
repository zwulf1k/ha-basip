"""Pictures, the lock, bus events and diagnostics."""

from pytest_homeassistant_custom_component.common import async_capture_events

from custom_components.basip.diagnostics import async_get_config_entry_diagnostics
from homeassistant.helpers import entity_registry as er

from .test_ha import add_panel, hosts, panel  # noqa: F401


def _entity(hass, suffix):
    return next(
        e.entity_id for e in er.async_get(hass).entities.values() if e.unique_id == f"panel-serial_{suffix}"
    )


async def test_ring_picture_bus_and_diagnostics(hass, panel, tmp_path):
    res = await add_panel(hass, panel)
    await hass.async_block_till_done()
    entry = res["result"]
    hass.config.media_dirs = {"local": str(tmp_path)}
    hass.config_entries.async_update_entry(entry, options={**entry.options, "save_pictures": True})
    await hass.async_block_till_done()
    coordinator = entry.runtime_data

    async def snapshot():
        return b"\xff\xd8picture"

    coordinator.client.snapshot = snapshot
    events = async_capture_events(hass, "basip_event")
    image = _entity(hass, "last_ring")
    assert hass.states.get(image).state == "unknown"
    panel.add(100, "lock_was_opened_by_exit_btn")
    await coordinator.async_refresh()
    panel.add(200, "outgoing_call")
    await coordinator.async_refresh()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert [e.data["type"] for e in events] == ["lock_was_opened_by_exit_btn", "ring"]
    assert hass.states.get(image).state != "unknown"
    assert [p.name.endswith("last_ring.jpg") for p in (tmp_path / "basip" / entry.entry_id).iterdir()] == [True]
    report = str(await async_get_config_entry_diagnostics(hass, entry))
    assert "secret" not in report and "panel-serial" not in report and panel.host not in report


async def test_lock(hass, panel):
    res = await add_panel(hass, panel)
    await hass.async_block_till_done()
    registry = er.async_get(hass)
    lock = _entity(hass, "lock")
    assert registry.entities[lock].disabled
    registry.async_update_entity(lock, disabled_by=None)
    await hass.config_entries.async_reload(res["result"].entry_id)
    await hass.async_block_till_done()
    await hass.services.async_call("lock", "unlock", {"entity_id": lock}, blocking=True)
    assert panel.opened == ["1"] and hass.states.get(lock).state == "unlocked"
    await hass.services.async_call("lock", "lock", {"entity_id": lock}, blocking=True)
    assert hass.states.get(lock).state == "locked"
