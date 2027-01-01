"""Имитации панели AV-03D и монитора AT-07L на локальных адресах."""

import asyncio
import hashlib
import re
import ssl
import struct
import subprocess

from aiohttp import web

from custom_components.basip.sip import Message

PANEL_INFO = {"firmware_version": "3.12.1", "api_version": "1.3.5", "device_name": "AV-03D",
              "device_type": "Panel", "device_serial_number": "panel-serial"}
MONITOR_INFO = {"firmware_version": "5.12.1", "api_version": "1.8.0", "device_name": "at-07l",
                "device_type": "monitor", "device_serial_number": "monitor-serial"}


class FakePanel:
    def __init__(self, info, password="secret"):
        self.info, self.password = info, password
        self.video, self.shown = None, None
        self.posts, self.runs, self.sections = [], [], {}
        self.files, self.stuck = {}, False
        self.video_rule = r"[a-zA-Z0-9]+"
        self.plain, self.to = [], None
        self.opened, self.log, self.logins, self.token = [], [], 0, None

    async def start(self):
        app = web.Application()
        app.router.add_get("/api/info", lambda r: web.json_response(self.info_()))
        app.router.add_get("/api/v1/login", self.login)
        app.router.add_get("/api/v1/log/items", self.items)
        app.router.add_route("*", "/api/v1/device/settings/rtsp", self.rtsp)
        app.router.add_get("/api/v1/access/general/lock/open/remote/accepted/{n}", self.open)
        if self.info["device_type"] == "monitor":
            app.router.add_get("/api/login", self.login)
            app.router.add_route("*", "/api/{path:.+}", self.section)
        else:
            app.router.add_route("*", "/api/v1/{path:.+}", self.section)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.host = "127.0.0.1:%d" % self.runner.addresses[0][1]

    async def secure(self, folder):
        """Как в новой прошивке: HTTP перенаправляет на HTTPS со своим сертификатом."""
        cert, key = folder / "c.pem", folder / "k.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
                        "-subj", "/CN=bas-ip", "-keyout", key, "-out", cert], check=True, capture_output=True)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert, key)
        site = web.TCPSite(self.runner, "127.0.0.1", 0, ssl_context=ctx)
        await site.start()
        port = self.runner.addresses[1][1]

        async def move(req):
            self.plain.append(req.path)
            raise web.HTTPMovedPermanently(f"https://{self.to or '127.0.0.1'}:{port}{req.path_qs}")

        app = web.Application()
        app.router.add_route("*", "/{path:.*}", move)
        self.front = web.AppRunner(app)
        await self.front.setup()
        await web.TCPSite(self.front, "127.0.0.1", 0).start()
        self.host = "127.0.0.1:%d" % self.front.addresses[0][1]

    def info_(self):
        return dict(self.info)

    async def login(self, req):
        self.logins += 1
        if req.query["password"] != hashlib.md5(self.password.encode()).hexdigest().upper():
            return web.json_response({"error": "bad"}, status=400)
        self.token = f"t{self.logins}"
        return web.json_response({"token": self.token, "account_type": "admin"})

    def ok(self, req):
        return req.headers.get("Authorization") == f"Bearer {self.token}"

    async def items(self, req):
        if not self.ok(req):
            return web.json_response({"error": "x"}, status=401)
        return web.json_response({"list_items": self.log[:10]})

    async def rtsp(self, req):
        if not self.ok(req):
            return web.json_response({"error": "x"}, status=401)
        if req.method == "POST":
            body = await req.json()
            if not re.fullmatch(self.video_rule, body["password"]):
                return web.json_response({"error": "Wrong password"}, status=400)
            self.video.user, self.video.password = body["username"], body["password"]
            return web.json_response({})
        return web.json_response({"username": self.video.user if self.video else "",
                                  "password": self.shown, "audio": False})

    async def section(self, req):
        path = req.match_info["path"]
        if path.startswith(("v0", "v1")):
            return web.Response(status=404)
        if not self.ok(req):
            return web.json_response({"error": "Log In"}, status=401)
        if req.method == "DELETE" and path.startswith("access/identifier/item/"):
            self.posts.append((path, None))
            return web.json_response({})
        if req.method == "PATCH":
            form = await req.post()
            self.files[path] = form["wav_file"].file.read()
            self.sections[path]["file"]["is_uploaded"] = True
            return web.json_response({})
        if req.method == "DELETE":
            del self.files[path]
            self.sections[path]["file"]["is_uploaded"] = False
            return web.json_response({})
        if req.method == "POST" and path == "access/identifier":
            self.posts.append((path, await req.json()))
            return web.json_response({"uid": 9})
        if req.method == "POST" and path.startswith("device/mode/"):
            if self.stuck:
                return web.json_response({"error": "x"}, status=400)
            kind, q = path.rpartition("/")[2], dict(req.query)
            self.posts.append((path, q))
            self.sections["device/mode/current"] = {
                "current_panel_mode": kind.capitalize(),
                **{{"noUnit": "no_unit"}.get(k, k): int(v) if v.isdigit() else v == "true" for k, v in q.items()}}
            return web.json_response({})
        if req.method == "POST":
            self.posts.append((path, dict(req.query) or await req.json()))
            if path in self.sections:
                self.sections[path] = self.posts[-1][1]
            return web.json_response({})
        if path in ("advanced/announcement/run", "system/reboot", "system/reboot/run"):
            self.runs.append(path)
            return web.json_response({})
        if path not in self.sections:
            return web.Response(status=404)
        return web.json_response(self.sections[path])

    async def open(self, req):
        if not self.ok(req):
            return web.json_response({"error": "x"}, status=401)
        self.opened.append(req.match_info["n"])
        return web.json_response({})

    def add(self, stamp, key, info=None):
        self.log.insert(0, {"timestamp": stamp, "category": "info", "name": {"key": key}, "info": info})


class FakeMonitor(asyncio.DatagramProtocol):
    """answer: снять трубку; via: как прислать код; code: что нажать."""

    def __init__(self, answer=True, via="rtp", code="#", status=None, silent=False,
                 lose=0, audio="0", echo=False, busy=0):
        self.answer, self.via, self.code = answer, via, code
        self.status, self.silent = status, silent
        self.lose, self.audio, self.payloads = lose, audio, set()
        self.seen, self.rtp_packets = [], 0
        self.echo, self.busy, self.sound = echo, busy, set()
        self.rang = asyncio.Event()

    async def start(self, host="127.0.0.1"):
        loop = asyncio.get_running_loop()
        self.t, _ = await loop.create_datagram_endpoint(lambda: self, local_addr=(host, 0))
        self.port = self.t.get_extra_info("sockname")[1]
        outer = self

        class Rtp(asyncio.DatagramProtocol):
            def datagram_received(self, data, addr):
                outer.rtp_packets += 1
                outer.payloads.add(data[1] & 0x7F)
                outer.sound.add(data[12:])
                if outer.echo:
                    outer.rtp.sendto(data, addr)

        self.rtp, _ = await loop.create_datagram_endpoint(Rtp, local_addr=(host, 0))

    def close(self):
        self.t.close()
        self.rtp.close()

    def reply(self, msg, status, body=""):
        lines = [f"SIP/2.0 {status}", *(f"Via: {v}" for v in msg.all("via")),
                 f"From: {msg.get('from')}", f"To: {msg.get('to')};tag=mon",
                 f"Call-ID: {msg.get('call-id')}", f"CSeq: {msg.get('cseq')}",
                 f"Contact: <sip:1@127.0.0.1:{self.port}>",
                 f"Content-Length: {len(body)}"]
        self.t.sendto(("\r\n".join(lines) + "\r\n\r\n" + body).encode(), self.peer)

    def request(self, method, body=""):
        lines = [f"{method} sip:ha@127.0.0.1 SIP/2.0", "Via: SIP/2.0/UDP 127.0.0.1;branch=z9hG4bKx",
                 f"From: {self.inv.get('to')};tag=mon", f"To: {self.inv.get('from')}",
                 f"Call-ID: {self.inv.get('call-id')}", f"CSeq: 5 {method}",
                 f"Content-Length: {len(body)}"]
        self.t.sendto(("\r\n".join(lines) + "\r\n\r\n" + body).encode(), self.peer)

    def datagram_received(self, data, addr):
        msg = Message(data)
        if msg.status:
            return
        self.seen.append(msg.method)
        self.peer = addr
        if self.silent:
            return
        if msg.method == "INVITE":
            self.inv = msg
            self.reply(msg, "180 Ringing")
            self.rang.set()
            if self.seen.count("INVITE") <= self.busy:
                self.reply(msg, "486 Busy Here")
            elif self.status:
                self.reply(msg, self.status)
            elif self.answer:
                port = self.rtp.get_extra_info("sockname")[1]
                self.reply(msg, "200 OK", f"v=0\r\nc=IN IP4 127.0.0.1\r\nm=audio {port} RTP/AVP {self.audio} 96\r\n"
                                          "a=rtpmap:96 telephone-event/8000\r\n")
        elif msg.method == "ACK" and not self.status:
            asyncio.get_running_loop().call_later(0.1, self.press)
        elif msg.method in ("CANCEL", "BYE") and self.seen.count(msg.method) <= self.lose:
            return
        elif msg.method == "CANCEL":
            self.reply(msg, "200 OK")
            self.reply(self.inv, "487 Request Terminated")
        elif msg.method == "BYE":
            self.reply(msg, "200 OK")

    def press(self):
        if self.via == "hangup":
            self.request("BYE")
        elif self.via == "info":
            self.request("INFO", f"Signal={self.code}\r\nDuration=160\r\n")
        elif self.via == "rtp":
            port = int(self.inv.body.split("m=audio ")[1].split()[0])
            for i, digit in enumerate(self.code):
                pkt = struct.pack("!BBHII", 0x80, 96, i, 1000 + i, 1) + bytes(
                    ["0123456789*#".index(digit), 0x80, 0, 160])
                for _ in range(3):
                    self.rtp.sendto(pkt, ("127.0.0.1", port))


class FakeRtsp:
    """RTSP с входом Digest."""

    SDP = ("v=0\r\nm=video 0 RTP/AVP 96\r\na=rtpmap:96 H264/90000\r\n"
           "m=audio 0 RTP/AVP 0\r\n")

    def __init__(self, user="video", password="cam"):
        self.user, self.password, self.tries = user, password, 0
        self.asked = []

    async def start(self):
        self.server = await asyncio.start_server(self.serve, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    async def serve(self, reader, writer):
        md5 = lambda t: hashlib.md5(t.encode()).hexdigest()
        try:
            while True:
                req = (await reader.readuntil(b"\r\n\r\n")).decode()
                self.asked.append(req)
                if not req.startswith("DESCRIBE"):
                    writer.write(f"RTSP/1.0 200 OK\r\n{re.search('CSeq.*', req)[0].strip()}\r\nSession: cam\r\n\r\n".encode())
                    continue
                uri = req.split()[1]
                good = md5(f"{md5(f'{self.user}:cam:{self.password}')}:n1:{md5(f'DESCRIBE:{uri}')}")
                self.tries += "Authorization" in req
                if f'response="{good}"' in req:
                    writer.write(f"RTSP/1.0 200 OK\r\nCSeq: 1\r\nContent-Length: {len(self.SDP)}\r\n\r\n{self.SDP}".encode())
                else:
                    writer.write(b'RTSP/1.0 401 Unauthorized\r\nWWW-Authenticate: Digest realm="cam", nonce="n1"\r\n\r\n')
        except (asyncio.IncompleteReadError, ConnectionError):
            writer.close()
