"""Client for the bas-IP HTTP API."""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import json
import secrets
from string import ascii_letters, ascii_lowercase, ascii_uppercase, digits
from typing import Any, NamedTuple

import aiohttp
from yarl import URL

TIMEOUT = aiohttp.ClientTimeout(total=8)

# Panels serve a versioned API, the AT-07L monitor serves it right under /api.
PANEL_BASES = ("/api/v1", "/api/v0")
MONITOR_BASES = ("/api",)

VIDEO_LOGIN = "/device/settings/rtsp"
USER_KEYS = ("username", "login", "user")
REDIRECTS = (301, 302, 303, 307, 308)


def _password() -> str:
    """Letters of both cases and digits, 18 characters."""
    return "".join(
        secrets.choice(kind)
        for kind in (
            *[ascii_letters + digits] * 15,
            ascii_lowercase,
            ascii_uppercase,
            digits,
        )
    )


class BasipError(Exception):
    """The device did not answer or answered with an error."""


class BasipAuthError(BasipError):
    """The username or password was rejected."""


class File(NamedTuple):
    """A file to upload."""

    field: str
    name: str
    data: bytes


class BasipClient:
    """Requests to a device.

    After a rejected login the client never retries by itself: three wrong
    passwords in a row make the device block Home Assistant's address.
    """

    def __init__(
        self,
        session: aiohttp.ClientSession,
        host: str,
        username: str | None = None,
        password: str | None = None,
        bases: tuple[str, ...] = PANEL_BASES,
    ) -> None:
        self._session = session
        self.host = host
        self._username = username
        self._password = password
        self._bases = bases
        self._origin = URL(f"http://{host}")
        self._base: str | None = None
        self._token: str | None = None
        self._log_path: str | None = None
        self._rejected = False
        self._login_lock = asyncio.Lock()

    @property
    def rejected(self) -> bool:
        """The device has already rejected this password."""
        return self._rejected

    async def _get(
        self,
        path: str,
        params: dict[str, str] | None = None,
        auth: bool = False,
        body: Any = None,
        method: str | None = None,
    ) -> tuple[int, bytes]:
        """GET, or POST when there is a body."""
        status, answer, location = await self._send(path, params, auth, body, method)
        if status in REDIRECTS and self._origin.scheme == "http" and location:
            target = URL(location)
            if target.scheme == "https" and target.host == self._origin.host:
                # Newer firmware moves the API to HTTPS.
                self._origin = target.origin()
                status, answer, _ = await self._send(path, params, auth, body, method)
        return status, answer

    async def _send(
        self,
        path: str,
        params: dict[str, str] | None,
        auth: bool,
        body: Any,
        method: str | None,
    ) -> tuple[int, bytes, str | None]:
        headers = {"Authorization": f"Bearer {self._token}"} if auth else {}
        content: dict[str, Any] = {"json": body}
        if isinstance(body, File):
            # A form cannot be sent twice, so each attempt makes its own.
            form = aiohttp.FormData()
            form.add_field(
                body.field, body.data, filename=body.name, content_type="audio/wav"
            )
            content = {"data": form}
        try:
            async with self._session.request(
                method or ("GET" if body is None else "POST"),
                f"{self._origin}{path}",
                params=params,
                **content,
                headers=headers,
                timeout=TIMEOUT,
                allow_redirects=False,
                # The devices sign their own certificates.
                ssl=self._origin.scheme != "https",
            ) as resp:
                return resp.status, await resp.read(), resp.headers.get("Location")
        except (aiohttp.ClientError, TimeoutError) as err:
            # The aiohttp error text may contain a URL with the password hash.
            raise BasipError(f"cannot reach {self.host}: {type(err).__name__}") from None

    @staticmethod
    def _json(body: bytes) -> Any:
        try:
            return json.loads(body)
        except ValueError as err:
            raise BasipError("unexpected answer from the device") from err

    async def info(self) -> dict[str, Any]:
        """Model, firmware and device type. No login needed."""
        status, body = await self._get("/api/info")
        data = self._json(body) if status == 200 else None
        if not isinstance(data, dict) or "device_type" not in data:
            raise BasipError("no bas-IP device at this address")
        # Panels say "Panel", monitors say "monitor".
        data["device_type"] = str(data["device_type"]).lower()
        return data

    async def login(self) -> None:
        """Log in and remember the token."""
        if self._rejected:
            raise BasipAuthError("wrong username or password")
        digest = hashlib.md5(
            (self._password or "").encode(), usedforsecurity=False
        ).hexdigest()
        params = {"username": self._username or "", "password": digest.upper()}
        for base in (self._base,) if self._base else self._bases:
            status, body = await self._get(f"{base}/login", params)
            if status == 404:
                continue
            if status in (400, 401, 403):
                self._rejected = True
                raise BasipAuthError("wrong username or password")
            data = self._json(body) if status == 200 else None
            if not isinstance(data, dict) or not data.get("token"):
                raise BasipError(f"login failed, status {status}")
            self._base, self._token = base, data["token"]
            return
        raise BasipError("the device has no known API")

    async def _call(
        self,
        path: str,
        params: dict[str, str] | None = None,
        body: Any = None,
        method: str | None = None,
    ) -> tuple[int, bytes]:
        """Authorized request. Tokens live two hours, so a 401 renews it."""
        for attempt in range(2):
            used = self._token
            if used is None or attempt:
                async with self._login_lock:
                    if self._token == used:
                        await self.login()
            status, answer = await self._get(
                f"{self._base}{path}", params, True, body, method
            )
            if status != 401:
                return status, answer
        raise BasipAuthError("the device did not accept the token")

    async def call_log(self, limit: int = 10) -> list[dict[str, Any]]:
        """Latest log rows, newest first."""
        params = {"locale": "en", "limit": str(limit), "page_number": "1"}
        paths = (self._log_path,) if self._log_path else ("/log/items", "/log/list")
        for path in paths:
            status, body = await self._call(path, params)
            if status == 404:
                continue
            data = self._json(body) if status == 200 else None
            if not isinstance(data, dict):
                raise BasipError(f"log unavailable, status {status}")
            self._log_path = path
            items = data.get("list_items") or []
            return [item for item in items if isinstance(item, dict)]
        raise BasipError("the device has no log")

    async def read(
        self, path: str, params: dict[str, str] | None = None
    ) -> dict[str, Any] | None:
        """Раздел настроек. None, если прошивка его не знает."""
        status, body = await self._call(path, params)
        if status == 404:
            return None
        data = self._json(body) if status == 200 else None
        if not isinstance(data, dict):
            raise BasipError(f"{path} unavailable, status {status}")
        return data

    async def write(self, path: str, data: dict[str, Any]) -> None:
        """Save a settings section."""
        status, _ = await self._call(path, body=data)
        if status != 200:
            raise BasipError(f"the device rejected {path}, status {status}")

    async def upload(self, path: str, field: str, name: str, data: bytes) -> None:
        """Send a file."""
        status, _ = await self._call(path, body=File(field, name, data), method="PATCH")
        if status != 200:
            raise BasipError(f"the device rejected the file, status {status}")

    async def delete(self, path: str) -> None:
        status, _ = await self._call(path, method="DELETE")
        if status != 200:
            raise BasipError(f"the device did not delete {path}, status {status}")

    async def add(self, path: str, data: dict[str, Any]) -> None:
        """Create a record. The answer holds only its number."""
        status, _ = await self._call(path, body=data)
        if status not in (200, 201):
            raise BasipError(f"the device rejected {path}, status {status}")

    async def run(self, path: str, params: dict[str, str] | None = None) -> None:
        """Run a command. Values in the address go with a POST."""
        status, _ = await self._call(path, params, {} if params else None)
        if status != 200:
            raise BasipError(f"command {path} failed, status {status}")

    async def video_login(self) -> tuple[str | None, str | None]:
        """Video username and password. Newer firmware hides the password."""
        section = await self.read(VIDEO_LOGIN) or {}
        user = next((section[key] for key in USER_KEYS if section.get(key)), None)
        return user, section.get("password") or None

    async def new_video_login(self) -> tuple[str, str]:
        """Set a random video password on the panel, keep the username."""
        section = await self.read(VIDEO_LOGIN)
        if section is None:
            raise BasipError("the panel cannot change its video password")
        key = next((key for key in USER_KEYS if key in section), USER_KEYS[0])
        user = section.get(key) or "admin"
        password = _password()
        try:
            await self.write(VIDEO_LOGIN, {**section, key: user, "password": password})
        except BasipError:
            # Firmware 3.14 has stricter password rules, older one takes no symbols.
            password += "-"
            await self.write(VIDEO_LOGIN, {**section, key: user, "password": password})
        return user, password

    async def open_lock(self, lock: int) -> None:
        """Open a lock."""
        status, _ = await self._call(
            f"/access/general/lock/open/remote/accepted/{lock}"
        )
        if status != 200:
            raise BasipError(f"the lock did not open, status {status}")

    async def snapshot(self) -> bytes | None:
        """A snapshot from the panel camera."""
        status, body = await self._call("/photo/file")
        if status != 200 or not body:
            return None
        if body[:2] == b"\xff\xd8" or body[:4] == b"RIFF":
            return body
        text = body.strip().strip(b'"')
        if text.startswith(b"data:"):
            text = text.partition(b",")[2]
        try:
            return base64.b64decode(text, validate=True)
        except binascii.Error:
            return None


def event_key(item: dict[str, Any]) -> str:
    """Event key of a log row."""
    name = item.get("name")
    return str(name.get("key", "")) if isinstance(name, dict) else str(name or "")
