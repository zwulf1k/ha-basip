"""Check access to the panel video stream."""

from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass
import hashlib
import re

TIMEOUT = 6

OK = "ok"
AUTH = "auth"
OFFLINE = "offline"


@dataclass(frozen=True)
class Video:
    """Probe result and stream codecs."""

    status: str
    video: str | None = None
    audio: str | None = None


def _md5(text: str) -> str:
    return hashlib.md5(text.encode(), usedforsecurity=False).hexdigest()


def _authorization(challenge: str, user: str, password: str, uri: str) -> str | None:
    """Answer an auth challenge: Digest or Basic."""
    if challenge.lower().startswith("basic"):
        pair = base64.b64encode(f"{user}:{password}".encode()).decode()
        return f"Basic {pair}"
    fields = dict(re.findall(r'(\w+)="([^"]*)"', challenge))
    if not challenge.lower().startswith("digest") or "nonce" not in fields:
        return None
    realm, nonce = fields.get("realm", ""), fields["nonce"]
    secret = _md5(f"{user}:{realm}:{password}")
    head = f'username="{user}", realm="{realm}", nonce="{nonce}", uri="{uri}"'
    method = _md5(f"DESCRIBE:{uri}")
    if "auth" in fields.get("qop", "").split(","):
        cnonce = _md5(nonce)[:16]
        answer = _md5(f"{secret}:{nonce}:00000001:{cnonce}:auth:{method}")
        return f'Digest {head}, response="{answer}", qop=auth, nc=00000001, cnonce="{cnonce}"'
    return f'Digest {head}, response="{_md5(f"{secret}:{nonce}:{method}")}"'


def _codec(sdp: str, kind: str) -> str | None:
    """Codec of the first video or audio track."""
    match = re.search(rf"^m={kind} .*?(?=^m=|\Z)", sdp, re.M | re.S)
    if not match:
        return None
    codec = re.search(r"^a=rtpmap:\d+ ([^/\s]+)", match[0], re.M)
    if codec:
        return codec[1].upper()
    payload = match[0].split("\n")[0].split()[-1]
    return {"0": "PCMU", "8": "PCMA"}.get(payload)


async def probe(host: str, port: int, path: str, user: str, password: str) -> Video:
    """A single login attempt, so the panel does not block our address."""
    uri = f"rtsp://{host}:{port}/{path}"
    writer = None
    try:
        async with asyncio.timeout(TIMEOUT):
            reader, writer = await asyncio.open_connection(host, port)
            auth = None
            for number in (1, 2):
                lines = [
                    f"DESCRIBE {uri} RTSP/1.0",
                    f"CSeq: {number}",
                    "Accept: application/sdp",
                    "User-Agent: Home Assistant",
                ]
                if auth:
                    lines.append(f"Authorization: {auth}")
                writer.write(("\r\n".join(lines) + "\r\n\r\n").encode())
                await writer.drain()
                head = (await reader.readuntil(b"\r\n\r\n")).decode(errors="replace")
                size = re.search(r"^content-length:\s*(\d+)", head, re.I | re.M)
                body = await reader.readexactly(int(size[1])) if size else b""
                status = head.split(" ", 2)[1]
                if status == "200":
                    sdp = body.decode(errors="replace").replace("\r", "")
                    return Video(OK, _codec(sdp, "video"), _codec(sdp, "audio"))
                if status not in ("401", "403"):
                    return Video(OFFLINE)
                asked = re.search(r"^www-authenticate:\s*(.+?)\r?$", head, re.I | re.M)
                if auth or not asked:
                    return Video(AUTH)
                auth = _authorization(asked[1], user, password, uri)
                if auth is None:
                    return Video(AUTH)
    except (OSError, TimeoutError, asyncio.IncompleteReadError, ValueError, IndexError):
        return Video(OFFLINE)
    except asyncio.LimitOverrunError:
        return Video(OFFLINE)
    finally:
        if writer:
            writer.close()
    return Video(AUTH)
