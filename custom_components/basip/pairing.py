"""What the options menu of a panel needs: addresses, sounds, SIP account."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path
import tempfile
from typing import Any

from .api import BasipClient, BasipError

PANEL_MODE = "/device/mode/current"
# Each mode takes its own fields, spelled for the address line.
MODE_FIELDS = {
    "unit": {"building": "building", "unit": "unit", "device": "device"},
    "apartment": {
        "building": "building",
        "unit": "unit",
        "device": "device",
        "floor": "floor",
        "apartment": "apartment",
    },
    "wall": {"noUnit": "no_unit", "device": "device"},
}
MONITOR_ROOM = "/intercom/room"

SOUND_PATHS = {
    "ringback": "/advanced/notification/ringing/tone/sound",
    "call_start": "/advanced/notification/call-start/sound",
    "call_accepted": "/advanced/notification/conversation-start/sound",
    "incoming_call": "/advanced/notification/incoming-call/sound",
    "lock_open": "/advanced/notification/lock/open/sound",
}
SOUND_SECONDS = 10

NETWORK = "/network/settings"
ADDRESS_FIELDS = ("ip_address", "mask", "gateway", "dns")

SIP_ACCOUNT = "/device/sip/settings"
SIP_ENABLE = "/device/sip/enable"
SIP_STATUS = "/sip/status"
# What the panel's own web page sends when the password was not touched.
SAME_PASSWORD = "dummy_password_web"


@dataclass(frozen=True)
class Address:
    """Logical address: the panel looks for a monitor with the same one."""

    building: int
    unit: int
    floor: int
    apartment: int

    def __str__(self) -> str:
        return f"{self.building}-{self.unit}-{self.floor}-{self.apartment}"


def _number(data: dict[str, Any], *names: str) -> int:
    for name in names:
        value = data.get(name)
        if value is not None and str(value).isdigit():
            return int(value)
    raise BasipError("the address in the answer is not complete")


def _address(data: dict[str, Any]) -> Address:
    return Address(
        _number(data, "building"),
        _number(data, "unit"),
        _number(data, "floor"),
        _number(data, "apartment", "family"),
    )


async def monitor_address(client: BasipClient) -> Address:
    section = await client.read(MONITOR_ROOM) or await client.read(f"{MONITOR_ROOM}/")
    if section is None:
        raise BasipError("the monitor did not give its address")
    return _address(section)


@dataclass(frozen=True)
class PanelMode:
    kind: str
    address: Address | None
    device: int
    raw: dict[str, Any]


async def panel_mode(client: BasipClient) -> PanelMode:
    section = await client.read(PANEL_MODE)
    if section is None:
        raise BasipError("the panel did not give its mode")
    kind = str(section.get("current_panel_mode", "")).lower()
    address = _address(section) if kind == "apartment" else None
    return PanelMode(kind, address, _number(section, "device"), section)


async def write_mode(client: BasipClient, section: dict[str, Any]) -> None:
    """Save a mode in the form the panel returned it."""
    kind = str(section.get("current_panel_mode", "")).lower()
    if kind not in MODE_FIELDS:
        raise BasipError("unknown panel mode")
    values = {
        name: str(section[key]).lower() if isinstance(section[key], bool) else str(section[key])
        for name, key in MODE_FIELDS[kind].items()
        if section.get(key) is not None
    }
    await client.run(f"/device/mode/{kind}", values)


async def set_panel_address(client: BasipClient, mode: PanelMode, to: Address) -> None:
    """Give the panel the address of the monitor."""
    device = mode.device if mode.kind == "apartment" else 1
    await write_mode(
        client,
        {
            "current_panel_mode": "Apartment",
            "building": to.building,
            "unit": to.unit,
            "floor": to.floor,
            "apartment": to.apartment,
            "device": device,
        },
    )
    if (await panel_mode(client)).address != to:
        raise BasipError("the panel kept its previous address")


async def convert(ffmpeg: str, source: Path) -> bytes:
    """Any audio file as the only format the panel plays."""
    with tempfile.TemporaryDirectory() as folder:
        target = Path(folder, "sound.wav")
        process = await asyncio.create_subprocess_exec(
            ffmpeg, "-nostdin", "-v", "error", "-protocol_whitelist", "file",
            "-i", str(source), "-t", str(SOUND_SECONDS), "-vn", "-map_metadata", "-1",
            "-ac", "1", "-ar", "8000", "-c:a", "pcm_s16le",
            "-fflags", "+bitexact", "-flags:a", "+bitexact", str(target),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )  # fmt: skip
        try:
            code = await asyncio.wait_for(process.wait(), 30)
        except TimeoutError:
            process.kill()
            await process.wait()
            raise ValueError("took too long") from None
        loop = asyncio.get_running_loop()
        data = await loop.run_in_executor(None, target.read_bytes) if code == 0 else b""
    # An empty file still has its 44 byte header.
    if len(data) <= 44:
        raise ValueError("not an audio file")
    return data


async def upload_sound(client: BasipClient, path: str, data: bytes) -> None:
    await client.upload(path, "wav_file", "home-assistant.wav", data)
    await client.write(path, {"status": True})


async def restore_sound(client: BasipClient, path: str) -> None:
    section = await client.read(path) or {}
    if (section.get("file") or {}).get("is_uploaded"):
        await client.delete(path)


def sip_body(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    """The account as the panel expects it. An empty password keeps the old one."""
    proxy = new["proxy"].strip()
    if not proxy.lower().startswith(("sip:", "sips:")):
        proxy = f"sip:{proxy}"
    host = proxy.partition(":")[2].split(";")[0].rpartition("@")[2]
    return {
        **old,
        "proxy": proxy,
        "realm": (new.get("realm") or "").strip() or host.partition(":")[0],
        "outbound": (new.get("outbound") or "").strip(),
        "user": new["user"].strip(),
        "user_id": (new.get("user_id") or "").strip(),
        "password": new.get("password") or old.get("password") or SAME_PASSWORD,
        "transport": new["transport"],
        "registration_interval": int(new["registration_interval"]),
    }


async def save_sip(client: BasipClient, body: dict[str, Any], enabled: bool) -> None:
    await client.write(SIP_ACCOUNT, body)
    await client.write(SIP_ENABLE, {"sip_enable": enabled})


async def sip_registered(client: BasipClient, seconds: float = 15) -> bool:
    """Wait for the server to accept the panel."""
    loop = asyncio.get_running_loop()
    end = loop.time() + seconds
    while True:
        try:
            section = await client.read(SIP_STATUS) or {}
        except BasipError:
            section = {}
        if section.get("sip_status") == "OK":
            return True
        if loop.time() >= end:
            return False
        await asyncio.sleep(min(2, seconds))


def check_network(data: dict[str, Any]) -> dict[str, str] | None:
    """Static settings that cannot strand the panel, or None."""
    try:
        values = {key: str(IPv4Address(str(data[key]).strip())) for key in ADDRESS_FIELDS}
        net = IPv4Network(f"{values['ip_address']}/{values['mask']}", strict=False)
    except (KeyError, ValueError):
        return None
    ip = IPv4Address(values["ip_address"])
    if (
        net.prefixlen > 30
        or ip in (net.network_address, net.broadcast_address)
        or IPv4Address(values["gateway"]) not in net
        or values["gateway"] == values["ip_address"]
    ):
        return None
    return values


async def set_network(client: BasipClient, static: dict[str, str] | None) -> None:
    """Static address, or DHCP when None. The connection may drop mid-answer."""
    await client.write(f"{NETWORK}/{'static' if static else 'dhcp'}", static or {})
