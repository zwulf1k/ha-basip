import asyncio

import pytest

from custom_components.basip.sip import SipCall

from .fakes import FakeMonitor


async def call(mon, codes=("#",), ring=2, talk=0.6, during=None):
    await mon.start()
    opened = []

    async def on_open():
        opened.append(1)

    c = SipCall("127.0.0.1", 'Подъезд"\r\nX: y', list(codes), on_open, port=mon.port)
    if during:
        asyncio.get_running_loop().create_task(during(c, mon))
    result = await c.run(ring, talk)
    await asyncio.sleep(0.1)
    mon.close()
    return result, len(opened)


@pytest.mark.parametrize("via", ["rtp", "info"])
async def test_open(via):
    mon = FakeMonitor(via=via)
    assert await call(mon) == ("opened", 1)
    assert mon.seen[-1] == "BYE"
    assert mon.rtp_packets > 1


async def test_long_code_and_repeat():
    # Три копии каждого пакета считаются одним нажатием.
    assert await call(FakeMonitor(code="12"), codes=["12"]) == ("opened", 1)
    assert await call(FakeMonitor(code="1"), codes=["11"]) == ("ended", 0)


async def test_wrong_code():
    assert await call(FakeMonitor(code="5")) == ("ended", 0)


async def test_hangup():
    assert await call(FakeMonitor(via="hangup")) == ("ended", 0)


async def test_busy():
    mon = FakeMonitor(status="486 Busy Here")
    assert await call(mon) == ("declined", 0)
    assert mon.seen == ["INVITE", "ACK"]


async def test_no_answer():
    mon = FakeMonitor(answer=False)
    assert await call(mon, ring=0.3) == ("no_answer", 0)
    assert mon.seen == ["INVITE", "CANCEL", "ACK"]


async def test_cancel():
    async def during(c, mon):
        await mon.rang.wait()
        c.cancel()

    mon = FakeMonitor(answer=False)
    assert await call(mon, ring=5, during=during) == ("cancelled", 0)
    assert "CANCEL" in mon.seen


async def test_silent_monitor():
    mon = FakeMonitor(silent=True)
    assert await call(mon, ring=1.2) == ("failed", 0)
    assert mon.seen == ["INVITE", "INVITE"]


async def test_lost_bye_is_repeated():
    """Потерянный пакет не оставляет монитор в разговоре."""
    mon = FakeMonitor(lose=1)
    assert await call(mon) == ("opened", 1)
    assert mon.seen.count("BYE") == 2


async def test_lost_cancel_is_repeated():
    mon = FakeMonitor(answer=False, lose=1)
    assert await call(mon, ring=0.3) == ("no_answer", 0)
    assert mon.seen == ["INVITE", "CANCEL", "CANCEL", "ACK"]


async def test_far_end_codec():
    mon = FakeMonitor(audio="8 0")
    assert await call(mon) == ("opened", 1)
    assert mon.payloads == {8}
