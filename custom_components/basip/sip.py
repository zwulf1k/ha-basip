"""A single outgoing SIP call to the monitor, without a SIP server.

Does just what an intercom needs: ring, wait for an answer, accept the unlock
code (RFC 2833 or SIP INFO) and hang up. No audio is sent.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
import logging
import random
import re
import secrets
import struct

_LOGGER = logging.getLogger(__name__)

DTMF = "0123456789*#ABCD"
# RTP payload type to a 20 ms frame of silence: PCMU and PCMA.
FRAME = 160
SILENCE = {0: b"\xff" * FRAME, 8: b"\xd5" * FRAME}
# Speech waiting to be sent: at most 0.3 s, then only the last 0.1 s is kept.
MAX_SPEECH = 15 * FRAME
KEEP_SPEECH = 5 * FRAME
ALLOW = "INVITE, ACK, CANCEL, BYE, INFO, OPTIONS"

OPENED = "opened"
ENDED = "ended"
DECLINED = "declined"
NO_ANSWER = "no_answer"
CANCELLED = "cancelled"
FAILED = "failed"


class Message:
    """A parsed SIP message."""

    def __init__(self, data: bytes) -> None:
        head, _, body = data.partition(b"\r\n\r\n")
        lines = re.sub(r"\r\n[ \t]+", " ", head.decode("utf-8", "replace")).split(
            "\r\n"
        )
        self.start = lines[0]
        self.body = body.decode("utf-8", "replace")
        self.headers: list[tuple[str, str]] = []
        short = {"v": "via", "f": "from", "t": "to", "i": "call-id", "m": "contact"}
        for line in lines[1:]:
            name, sep, value = line.partition(":")
            if sep:
                name = name.strip().lower()
                self.headers.append((short.get(name, name), value.strip()))
        parts = self.start.split(" ", 2)
        self.status = (
            int(parts[1])
            if parts[0] == "SIP/2.0" and len(parts) > 1 and parts[1].isdigit()
            else None
        )
        self.method = None if parts[0] == "SIP/2.0" else parts[0].upper()

    def get(self, name: str) -> str:
        return next((v for k, v in self.headers if k == name), "")

    def all(self, name: str) -> list[str]:
        return [v for k, v in self.headers if k == name]


class _Udp(asyncio.DatagramProtocol):
    """Accept packets from the monitor's address only."""

    def __init__(self, host: str, handler: Callable[[bytes, tuple], None]) -> None:
        self._host = host
        self._handler = handler

    def datagram_received(self, data: bytes, addr: tuple) -> None:
        if addr[0] != self._host:
            return
        try:
            self._handler(data, addr)
        except (ValueError, IndexError, struct.error):
            _LOGGER.debug("Malformed packet from %s", addr[0])


class SipCall:
    """A call placed by Home Assistant."""

    def __init__(
        self,
        host: str,
        name: str,
        codes: list[str],
        on_open: Callable[[], Awaitable[None]],
        on_answer: Callable[[], None] | None = None,
        port: int = 5060,
        on_audio: Callable[[bytes], None] | None = None,
    ) -> None:
        self.host = host
        self.port = port
        self.answered = False
        self._name = re.sub(r'[\r\n"\\]', "", name)
        self._codes = [code for code in codes if code]
        self._on_open = on_open
        self._on_answer = on_answer
        # With a listener this is a conversation, always in PCMU.
        self._on_audio = on_audio
        self._speech = bytearray()
        self._call_id = secrets.token_hex(12)
        self._tag = secrets.token_hex(6)
        self._branch = "z9hG4bK" + secrets.token_hex(8)
        self._to = f"<sip:1@{host}>"
        self._target = f"sip:1@{host}:{port}"
        self._cseq = 1
        self._digits = ""
        self._dtmf_type = 101
        self._audio_type = 0
        self._bye_done = asyncio.Event()
        self._hung_up = False
        self._dtmf_seen: int | None = None
        self._rtp_to: tuple[str, int] | None = None
        self._provisional = asyncio.Event()
        self._final = asyncio.Event()
        self._done = asyncio.Event()
        self._cancelled = False
        self._result = FAILED
        self._sip: asyncio.DatagramTransport | None = None
        self._rtp: asyncio.DatagramTransport | None = None

    def speak(self, audio: bytes) -> None:
        """Queue PCMU sound for the far end. Late sound is dropped."""
        self._speech += audio
        if len(self._speech) > MAX_SPEECH:
            del self._speech[:-KEEP_SPEECH]

    def cancel(self) -> None:
        """Stop the call: the visitor left or the door was opened elsewhere."""
        self._cancelled = True
        self._done.set()

    async def run(self, ring_timeout: float, talk_timeout: float) -> str:
        """Run the call from start to finish."""
        loop = asyncio.get_running_loop()
        probe, _ = await loop.create_datagram_endpoint(
            asyncio.DatagramProtocol, remote_addr=(self.host, self.port)
        )
        self._ip = probe.get_extra_info("sockname")[0]
        peer = probe.get_extra_info("peername")[0]
        probe.close()
        tasks: list[asyncio.Task] = []
        try:
            self._sip, _ = await loop.create_datagram_endpoint(
                lambda: _Udp(peer, self._on_sip), local_addr=(self._ip, 0)
            )
            self._rtp, _ = await loop.create_datagram_endpoint(
                lambda: _Udp(peer, self._on_rtp), local_addr=(self._ip, 0)
            )
            self._sip_port = self._sip.get_extra_info("sockname")[1]
            self._rtp_port = self._rtp.get_extra_info("sockname")[1]
            tasks.append(asyncio.create_task(self._invite()))
            with suppress(TimeoutError):
                await asyncio.wait_for(self._done_or_final(), ring_timeout)

            if not self._final.is_set():
                await self._send_cancel()
                if self._cancelled:
                    return CANCELLED
                return NO_ANSWER if self._provisional.is_set() else FAILED
            if not self.answered:
                return self._result

            self._result = ENDED
            if self._on_answer:
                self._on_answer()
            tasks.append(asyncio.create_task(self._silence()))
            with suppress(TimeoutError):
                await asyncio.wait_for(self._done.wait(), talk_timeout)
            if self._result == OPENED:
                await self._on_open()
            await self._bye()
            return self._result
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            # Let the last packets go out.
            await asyncio.sleep(0.05)
            for transport in (self._sip, self._rtp):
                if transport:
                    transport.close()

    async def _done_or_final(self) -> None:
        waits = [
            asyncio.create_task(self._done.wait()),
            asyncio.create_task(self._final.wait()),
        ]
        try:
            await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in waits:
                task.cancel()

    # --- outgoing messages ---

    def _send(self, start: str, headers: list[str], body: str = "") -> None:
        text = "\r\n".join([start, *headers, f"Content-Length: {len(body.encode())}"])
        self._sip.sendto(f"{text}\r\n\r\n{body}".encode(), (self.host, self.port))

    def _head(self, method: str, branch: str, cseq: int, to: str) -> list[str]:
        me = f"sip:ha@{self._ip}:{self._sip_port}"
        return [
            f"Via: SIP/2.0/UDP {self._ip}:{self._sip_port};branch={branch};rport",
            "Max-Forwards: 70",
            f'From: "{self._name}" <sip:ha@{self._ip}>;tag={self._tag}',
            f"To: {to}",
            f"Call-ID: {self._call_id}",
            f"CSeq: {cseq} {method}",
            f"Contact: <{me}>",
            f"Allow: {ALLOW}",
            "User-Agent: HomeAssistant-basip",
        ]

    async def _invite(self) -> None:
        other = [] if self._on_audio else ["a=rtpmap:8 PCMA/8000"]
        sdp = "\r\n".join(
            [
                "v=0",
                f"o=ha {random.randrange(1, 2**31)} 1 IN IP4 {self._ip}",
                "s=intercom",
                f"c=IN IP4 {self._ip}",
                "t=0 0",
                f"m=audio {self._rtp_port} RTP/AVP 0 {'8 ' if other else ''}101",
                "a=rtpmap:0 PCMU/8000",
                *other,
                "a=rtpmap:101 telephone-event/8000",
                "a=fmtp:101 0-16",
                "a=sendrecv",
                "",
            ]
        )
        headers = self._head("INVITE", self._branch, 1, self._to)
        headers.append("Content-Type: application/sdp")
        delay = 0.5
        for _ in range(7):
            self._send(f"INVITE sip:1@{self.host}:{self.port} SIP/2.0", headers, sdp)
            with suppress(TimeoutError):
                await asyncio.wait_for(self._provisional.wait(), delay)
                return
            delay = min(delay * 2, 4)
        self._done.set()

    async def _send_cancel(self) -> None:
        # Nothing to cancel before the first reply: the monitor has not seen the call.
        if not self._provisional.is_set():
            return
        await self._repeat(
            f"CANCEL sip:1@{self.host}:{self.port} SIP/2.0",
            self._head("CANCEL", self._branch, 1, f"<sip:1@{self.host}>"),
            self._final,
        )
        if self.answered:
            # Answered at the same moment: the call exists and must be ended.
            await self._bye()

    def _ack(self, ok: bool) -> None:
        branch = "z9hG4bK" + secrets.token_hex(8) if ok else self._branch
        target = self._target if ok else f"sip:1@{self.host}:{self.port}"
        self._send(f"ACK {target} SIP/2.0", self._head("ACK", branch, 1, self._to))

    async def _bye(self) -> None:
        if self._hung_up:
            return
        self._cseq += 1
        branch = "z9hG4bK" + secrets.token_hex(8)
        await self._repeat(
            f"BYE {self._target} SIP/2.0",
            self._head("BYE", branch, self._cseq, self._to),
            self._bye_done,
        )

    async def _repeat(
        self, start: str, headers: list[str], done: asyncio.Event
    ) -> None:
        """Send until confirmed: a lost packet must not leave the monitor ringing."""
        for delay in (0.5, 0.5, 1, 1, 1):
            self._send(start, headers)
            with suppress(TimeoutError):
                await asyncio.wait_for(done.wait(), delay)
                return

    # --- incoming messages ---

    def _on_sip(self, data: bytes, addr: tuple) -> None:
        msg = Message(data)
        if msg.get("call-id") != self._call_id:
            return
        if msg.method:
            self._on_request(msg, addr)
            return
        kind = msg.get("cseq").upper()
        if msg.status is not None and "BYE" in kind and msg.status >= 200:
            self._bye_done.set()
        if msg.status is None or "INVITE" not in kind:
            return
        self._provisional.set()
        if msg.status < 200:
            return
        self._to = msg.get("to") or self._to
        if msg.status < 300:
            if contact := re.search(r"sip:[^>;\s]+", msg.get("contact")):
                self._target = contact.group()
            if not self._final.is_set():
                self.answered = True
                self._read_sdp(msg.body)
            self._ack(ok=True)
        else:
            self._ack(ok=False)
            if not self._final.is_set():
                self._result = DECLINED if msg.status in (480, 486, 603) else FAILED
                _LOGGER.debug("Monitor replied %s", msg.start)
        self._final.set()

    def _on_request(self, msg: Message, addr: tuple) -> None:
        if msg.method == "ACK":
            return
        code = {
            "INVITE": "488 Not Acceptable Here",
        }.get(msg.method, "200 OK")
        headers = [f"Via: {via}" for via in msg.all("via")]
        headers += [
            f"From: {msg.get('from')}",
            f"To: {msg.get('to')}",
            f"Call-ID: {self._call_id}",
            f"CSeq: {msg.get('cseq')}",
        ]
        text = "\r\n".join([f"SIP/2.0 {code}", *headers, "Content-Length: 0"])
        self._sip.sendto(f"{text}\r\n\r\n".encode(), addr)
        if msg.method == "BYE":
            self._hung_up = True
            self._bye_done.set()
            self._done.set()
        elif msg.method == "INFO":
            match = re.search(r"Signal\s*=\s*([0-9*#A-D]+)", msg.body, re.I)
            text = match.group(1) if match else msg.body.strip()
            if re.fullmatch(r"[0-9*#A-Da-d]{1,4}", text):
                for digit in text.upper():
                    self._digit(digit)

    def _read_sdp(self, body: str) -> None:
        host = re.search(r"^c=IN IP4 (\S+)", body, re.M)
        port = re.search(r"^m=audio (\d+) \S+ ?([\d ]*)", body, re.M)
        if port and int(port.group(1)):
            self._rtp_to = (host.group(1) if host else self.host, int(port.group(1)))
            # Talk in the codec the monitor put first.
            kinds = [int(kind) for kind in port.group(2).split()]
            self._audio_type = next((kind for kind in kinds if kind in SILENCE), 0)
        if kind := re.search(r"^a=rtpmap:(\d+) telephone-event", body, re.M | re.I):
            self._dtmf_type = int(kind.group(1))

    def _on_rtp(self, data: bytes, addr: tuple) -> None:
        if len(data) < 16:
            return
        kind = data[1] & 0x7F
        if self._on_audio and kind == 0:
            self._on_audio(data[12 + 4 * (data[0] & 0x0F) :])
            return
        if kind != self._dtmf_type:
            return
        stamp = struct.unpack_from("!I", data, 4)[0]
        event = data[12 + 4 * (data[0] & 0x0F)]
        # One key press arrives as several packets with the same timestamp.
        if stamp == self._dtmf_seen or event >= len(DTMF):
            return
        self._dtmf_seen = stamp
        self._digit(DTMF[event])

    def _digit(self, digit: str) -> None:
        if not self.answered or self._done.is_set():
            return
        self._digits = (self._digits + digit)[-8:]
        _LOGGER.debug("The monitor sent a code of %d digits", len(self._digits))
        if any(self._digits.endswith(code) for code in self._codes):
            self._result = OPENED
            self._done.set()

    async def _silence(self) -> None:
        """Send speech, or silence so the far end does not drop the call."""
        if not self._rtp_to:
            return
        seq, stamp = random.randrange(2**16), random.randrange(2**31)
        ssrc = random.randrange(2**32)
        clock = asyncio.get_running_loop().time
        due = clock()
        while True:
            head = struct.pack("!BBHII", 0x80, self._audio_type, seq, stamp, ssrc)
            sound = SILENCE[self._audio_type]
            if len(self._speech) >= FRAME:
                sound = bytes(self._speech[:FRAME])
                del self._speech[:FRAME]
            self._rtp.sendto(head + sound, self._rtp_to)
            seq, stamp = (seq + 1) % 2**16, (stamp + FRAME) % 2**32
            due = max(due + 0.02, clock() - 0.1)
            await asyncio.sleep(max(0, due - clock()))
