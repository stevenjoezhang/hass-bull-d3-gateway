"""Minimal MosHome client used only by the D3 MQTT gateway."""

from __future__ import annotations

import asyncio
import base64
import hmac
import json
import logging
import os
import uuid
from datetime import datetime, timezone
from hashlib import md5, sha256
from urllib.parse import parse_qsl, urlencode, urljoin

from aiohttp import ClientError, ClientSession, ClientTimeout
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from .const import PID
from .models import D3Device

_LOGGER = logging.getLogger(__name__)

API_URL = "https://api.iotbull.com"
APP_KEY = "2037288812025"
APP_SECRET = b"XxNjYxonJBt6DskF368fdjLEQZC9ziMeLOZPf"
APP_VERSION = "5.1.13"
APP_CLIENT_ID = "paascloudclientuic"
APP_CLIENT_SECRET = "paascloudClientSecret"
LOGIN_AES_KEY = "cjJ2R1dCQTNRQVJOblJsUg=="


class CloudError(RuntimeError):
    """Base cloud error."""


class AuthenticationError(CloudError):
    """Stored credentials were rejected."""


class NetworkError(CloudError):
    """Cloud request failed before a valid response was received."""


class SessionExpired(CloudError):
    """Cloud access token needs to be replaced."""


class MosHomeClient:
    """Narrow client for login, PID 309 discovery and BLE confirmation."""

    def __init__(
        self,
        session: ClientSession,
        username: str | None = None,
        password: str | None = None,
    ) -> None:
        self._session = session
        self.username = username
        self.password = password
        self.access_token: str | None = None
        self.openid = ""
        self._login_lock = asyncio.Lock()
        self._timeout = ClientTimeout(total=12)

    @staticmethod
    def _sha256(value: str) -> str:
        return sha256(value.encode()).hexdigest()

    @staticmethod
    def _encrypt_username(value: str) -> str:
        value = value.strip()
        plain = value.encode()
        padding = 16 - len(plain) % 16
        padded = plain + bytes((padding,)) * padding
        iv = os.urandom(16)
        encryptor = Cipher(
            algorithms.AES(base64.b64decode(LOGIN_AES_KEY)), modes.CBC(iv)
        ).encryptor()
        return (iv + encryptor.update(padded) + encryptor.finalize()).hex().upper()

    async def async_login(self, username: str, password: str) -> None:
        """Log in with the same password derivation as MosHome 5.1.13."""
        async with self._login_lock:
            form = {
                "username": self._encrypt_username(username),
                "password": self._sha256(
                    self._sha256(password) + self._sha256("GONGNIU")
                ),
            }
            response = await self._request(
                "POST",
                "/mos/uic/v2/auth/form",
                "application/x-www-form-urlencoded; charset=utf-8",
                {"Login_parameter": "APP_PWD"},
                urlencode(form),
                form_params=form,
            )
            if not response.get("success"):
                code = response.get("code")
                if code in (901001, 901006, 901015):
                    raise AuthenticationError("invalid_auth")
                raise CloudError(
                    f"login rejected: code={code}, message={response.get('message')!r}"
                )
            result = response.get("result")
            if not isinstance(result, dict) or not result.get("access_token"):
                raise CloudError("login response did not contain an access token")
            self.username = username
            self.password = password
            self.access_token = str(result["access_token"])
            self.openid = str(result.get("openid", ""))

    async def _async_relogin(self, stale_token: str | None) -> None:
        async with self._login_lock:
            if self.access_token != stale_token:
                return
            if not self.username or self.password is None:
                raise AuthenticationError("invalid_auth")

            form = {
                "username": self._encrypt_username(self.username),
                "password": self._sha256(
                    self._sha256(self.password) + self._sha256("GONGNIU")
                ),
            }
            response = await self._request(
                "POST",
                "/mos/uic/v2/auth/form",
                "application/x-www-form-urlencoded; charset=utf-8",
                {"Login_parameter": "APP_PWD"},
                urlencode(form),
                form_params=form,
            )
            if not response.get("success"):
                raise AuthenticationError("invalid_auth")
            result = response.get("result")
            if not isinstance(result, dict) or not result.get("access_token"):
                raise AuthenticationError("invalid_auth")
            self.access_token = str(result["access_token"])
            self.openid = str(result.get("openid", self.openid))

    async def _authenticated_request(
        self,
        method: str,
        path: str,
        body: str = "",
    ) -> dict:
        for attempt in range(2):
            stale_token = self.access_token
            try:
                return await self._request(
                    method,
                    path,
                    "application/json",
                    {"Authorization": f"Bearer {self.access_token}"},
                    body,
                )
            except SessionExpired:
                if attempt:
                    raise AuthenticationError("invalid_auth")
                await self._async_relogin(stale_token)
        raise RuntimeError("unreachable")

    @staticmethod
    def _require_success(response: dict, operation: str) -> dict:
        if response.get("success") is True or (
            "success" not in response and response.get("code") == 200
        ):
            return response
        raise CloudError(
            f"{operation} rejected: code={response.get('code')}, "
            f"message={response.get('message')!r}"
        )

    async def async_get_d3_devices(self) -> list[D3Device]:
        """Return every distinct PID 309 device from every account family."""
        families_response = self._require_success(
            await self._authenticated_request("GET", "/v2/families"),
            "get families",
        )
        families = families_response.get("result")
        if not isinstance(families, list):
            raise CloudError("get families returned an invalid result")

        devices: dict[str, D3Device] = {}
        for family in families:
            if not isinstance(family, dict) or "familyId" not in family:
                continue
            family_id = family["familyId"]
            family_name = str(family.get("familyName", ""))
            await self.async_switch_family(family_id)
            rooms_response = self._require_success(
                await self._authenticated_request("GET", "/mos/home/v3/rooms"),
                "get rooms",
            )
            result = rooms_response.get("result")
            room_groups = result.get("devices", []) if isinstance(result, dict) else []
            if not isinstance(room_groups, list):
                continue
            for group in room_groups:
                entries = group.get("deviceList", []) if isinstance(group, dict) else []
                if not isinstance(entries, list):
                    continue
                for info in entries:
                    device = self._parse_d3(info, str(family_id), family_name)
                    if device is not None:
                        current = devices.get(device.iot_id)
                        if current is None or (
                            current.label == "D3-B32EB"
                            and device.label != current.label
                        ):
                            devices[device.iot_id] = device
        return sorted(devices.values(), key=lambda item: (item.label, item.iot_id))

    @staticmethod
    def _parse_d3(info: object, family_id: str, family_name: str) -> D3Device | None:
        if not isinstance(info, dict):
            return None
        product = info.get("product")
        if not isinstance(product, dict):
            return None
        try:
            product_id = int(product.get("globalProductId"))
        except (TypeError, ValueError):
            return None
        if product_id != PID:
            return None
        iot_id = info.get("iotId")
        device_name = info.get("deviceName", info.get("dn"))
        if not isinstance(iot_id, str) or not iot_id:
            return None
        if not isinstance(device_name, str):
            return None
        device_name = device_name.replace(":", "").upper()
        if len(device_name) != 12 or any(
            character not in "0123456789ABCDEF" for character in device_name
        ):
            return None
        label = str(info.get("nickName") or "D3-B32EB")
        return D3Device(iot_id, device_name, label, family_id, family_name)

    async def async_switch_family(self, family_id: str | int) -> None:
        """Select the family that owns the device used by later BLE calls."""
        self._require_success(
            await self._authenticated_request(
                "POST", f"/v1/families/{family_id}/switch", "{}"
            ),
            f"switch family {family_id}",
        )

    async def async_confirm_random(self, device_name: str) -> str:
        response = self._require_success(
            await self._authenticated_request(
                "POST",
                "/mos/ble/v1/confirmRandom",
                json.dumps({"pid": str(PID), "dn": device_name}, separators=(",", ":")),
            ),
            "confirmRandom",
        )
        result = response.get("result")
        random_value = result.get("random") if isinstance(result, dict) else result
        if not isinstance(random_value, str) or len(random_value.encode()) != 16:
            raise CloudError("confirmRandom did not return a 16-byte value")
        return random_value

    async def async_confirm_device(
        self, device_name: str, random_value: str, cipher: bytes
    ) -> str:
        response = self._require_success(
            await self._authenticated_request(
                "POST",
                "/mos/ble/v1/confirmDevice",
                json.dumps(
                    {
                        "random": random_value,
                        "pid": str(PID),
                        "dn": device_name,
                        "cipher": cipher.hex().upper(),
                    },
                    separators=(",", ":"),
                ),
            ),
            "confirmDevice",
        )
        result = response.get("result")
        key = result.get("bleKey") if isinstance(result, dict) else result
        if not isinstance(key, str) or len(key) != 32:
            raise CloudError("confirmDevice did not return a 16-byte key")
        try:
            bytes.fromhex(key)
        except ValueError as error:
            raise CloudError("confirmDevice returned a non-hex key") from error
        return key.upper()

    @staticmethod
    def _canonical_resource(path: str, form_params: dict[str, str] | None) -> str:
        if not form_params:
            return path
        query = "&".join(
            f"{key}={value}" if value else key
            for key, value in sorted(form_params.items())
        )
        return f"{path}?{query}" if query else path

    @classmethod
    def _headers(
        cls,
        method: str,
        path: str,
        content_type: str,
        form_params: dict[str, str] | None,
        body: str,
    ) -> dict[str, str]:
        now = datetime.now(timezone.utc)
        date = now.strftime("%a, %d %b %Y %H:%M:%S GMT")
        ca_headers = {
            "x-ca-key": APP_KEY,
            "x-ca-nonce": str(uuid.uuid4()),
            "x-ca-signature-method": "HmacSHA256",
            "x-ca-timestamp": str(int(now.timestamp() * 1000)),
        }
        canonical_headers = "".join(
            f"{key}:{value}\n" for key, value in sorted(ca_headers.items())
        )
        content_md5 = ""
        if body and not form_params:
            content_md5 = base64.b64encode(md5(body.encode()).digest()).decode()
        signing_payload = (
            f"{method}\napplication/json; charset=utf-8\n{content_md5}\n"
            f"{content_type}\n{date}\n{canonical_headers}"
            f"{cls._canonical_resource(path, form_params)}"
        )
        signature = base64.b64encode(
            hmac.new(APP_SECRET, signing_payload.encode(), sha256).digest()
        ).decode()
        headers = {
            "Host": "api.iotbull.com",
            "X-Ca-Key": APP_KEY,
            "X-Ca-Nonce": ca_headers["x-ca-nonce"],
            "X-Ca-Signature-Method": "HmacSHA256",
            "X-Ca-Timestamp": ca_headers["x-ca-timestamp"],
            "X-Ca-Signature-Headers": ",".join(sorted(ca_headers)),
            "X-Ca-Signature": signature,
            "CA_VERSION": "1",
            "Authorization": "Basic "
            + base64.b64encode(
                f"{APP_CLIENT_ID}:{APP_CLIENT_SECRET}".encode()
            ).decode(),
            "X-App-Platform": "android",
            "X-App-Version": APP_VERSION,
            "User-Agent": "ALIYUN-ANDROID-DEMO",
            "Accept": "application/json; charset=utf-8",
            "Accept-Language": "zh-Hans;q=1, zh-Hant-CN;q=0.9, en-CN;q=0.8",
            "Accept-Encoding": "gzip",
            "Date": date,
            "Content-Type": content_type,
        }
        if content_md5:
            headers["Content-Md5"] = content_md5
        return headers

    async def _request(
        self,
        method: str,
        path: str,
        content_type: str,
        extra_headers: dict[str, str],
        body: str,
        *,
        form_params: dict[str, str] | None = None,
    ) -> dict:
        if form_params is None and content_type.startswith(
            "application/x-www-form-urlencoded"
        ):
            form_params = dict(parse_qsl(body, keep_blank_values=True))
        headers = {
            **self._headers(method, path, content_type, form_params, body),
            **extra_headers,
        }
        try:
            async with self._session.request(
                method,
                urljoin(API_URL, path),
                headers=headers,
                data=body,
                timeout=self._timeout,
            ) as response:
                raw = await response.text()
        except (ClientError, TimeoutError) as error:
            raise NetworkError("connection_failed") from error
        try:
            result = json.loads(raw)
        except json.JSONDecodeError as error:
            raise NetworkError("invalid_response") from error
        if not isinstance(result, dict):
            raise NetworkError("invalid_response")
        _LOGGER.debug(
            "MosHome request path=%s status=%s success=%s code=%s",
            path,
            response.status,
            result.get("success"),
            result.get("code"),
        )
        if result.get("error") == "invalid_token" or result.get("code") == 9008:
            raise SessionExpired
        return result
