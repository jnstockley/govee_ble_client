"""Opt-in Govee Home sign-in and token refresh."""

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from math import isfinite
from urllib.request import Request
from uuid import uuid4

from ._cloud_http import request_json
from .exceptions import GoveeAccountLoginError, GoveeVerificationRequiredError

_APP_URL = "https://app2.govee.com"
_LOGIN_PATH = "/account/rest/account/v2/login"
_VERIFICATION_PATH = "/account/rest/account/v1/verification"
_REFRESH_PATH = "/bff-app/v2/account/refresh-token"
_APP_VERSION = "7.7.20"
_SYSTEM_VERSION = "15.8.5"


@dataclass(frozen=True, slots=True)
class GoveeAccountCredentials:
    """The app API access token, client ID, and optional refresh information."""

    account_token: str = field(repr=False)
    client_id: str
    refresh_token: str | None = field(default=None, repr=False)
    expires_at: int | None = None


class GoveeAccountLogin:
    """Use one client ID across sign-in, email verification, and refresh."""

    def __init__(self, *, client_id: str | None = None, timeout: float = 10.0) -> None:
        if isinstance(timeout, bool) or not isfinite(timeout) or timeout <= 0:
            raise ValueError("Account request timeout must be finite and positive")
        if client_id is None:
            client_id = str(uuid4())
        client_id = client_id.strip()
        if not client_id or not client_id.isascii() or not client_id.isprintable():
            raise ValueError("Client ID must contain printable ASCII characters")
        self._client_id = client_id
        self._timeout = timeout

    @property
    def client_id(self) -> str:
        """Return the client ID sent with every request."""
        return self._client_id

    async def request_verification(self, email: str) -> None:
        """Ask Govee to email a verification code for this client ID."""
        await self._post(_VERIFICATION_PATH, {"email": _email(email), "type": 8})

    async def login(
        self, email: str, password: str, *, code: str | None = None
    ) -> GoveeAccountCredentials:
        """Return account credentials or raise if Govee requires verification."""
        if not password:
            raise ValueError("Govee account password is required")
        body = {
            "email": _email(email),
            "password": password,
            "client": self.client_id,
        }
        if code and code.strip():
            body["code"] = code.strip()
        document = await self._post(_LOGIN_PATH, body)
        return self._credentials(document.get("client"))

    async def refresh(
        self, refresh_token: str, *, account_token: str | None = None
    ) -> GoveeAccountCredentials:
        """Exchange a refresh token for a new credential pair without a code."""
        token = _token(refresh_token)
        if token is None:
            raise ValueError("Govee refresh token is required")
        # Type 0 and IoT version 6 match the goveetl v1.4.0 refresh request.
        document = await self._post(
            _REFRESH_PATH,
            {"refreshToken": token, "type": 0},
            account_token=account_token,
            iot_version="6",
        )
        credentials = self._credentials(document.get("data"))
        if credentials.refresh_token is None:
            raise GoveeAccountLoginError(
                "Govee refresh response was missing a replacement refresh token"
            )
        return credentials

    def _credentials(self, payload: object) -> GoveeAccountCredentials:
        data = payload if isinstance(payload, Mapping) else {}
        token = _token(data.get("token"))
        if token is None:
            raise GoveeAccountLoginError("Govee response was missing an account token")
        expires = data.get("tokenExpireTime")
        return GoveeAccountCredentials(
            account_token=token,
            client_id=self.client_id,
            refresh_token=_token(data.get("refreshToken")),
            expires_at=expires if type(expires) is int and expires > 0 else None,
        )

    async def _post(
        self,
        path: str,
        body: Mapping[str, object],
        *,
        account_token: str | None = None,
        iot_version: str = "0",
    ) -> Mapping[str, object]:
        # Match the Govee Home identity used by goveetl v1.4.0 for account login.
        request = Request(
            f"{_APP_URL}{path}",
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "Accept-Language": "en",
                "country": "US",
                "timezone": "UTC",
                "appVersion": _APP_VERSION,
                "clientId": self.client_id,
                "clientType": "1",
                "envId": "0",
                "iotVersion": iot_version,
                "sysVersion": _SYSTEM_VERSION,
                "User-Agent": (
                    f"GoveeHome/{_APP_VERSION} (com.ihoment.GoVeeSensor; "
                    f"build:8; iOS {_SYSTEM_VERSION}) Alamofire/5.11.0"
                ),
            },
        )
        if token := _token(account_token):
            request.add_header("Authorization", f"Bearer {token}")
        document = await request_json(
            request, self._timeout, "account", GoveeAccountLoginError
        )
        status = document.get("status")
        if status in (454, "454") and path == _LOGIN_PATH:
            raise GoveeVerificationRequiredError(
                "Govee requires a valid email verification code"
            )
        if status not in (200, "200"):
            suffix = f" (status {status})" if type(status) is int else ""
            raise GoveeAccountLoginError("Govee rejected the account request" + suffix)
        return document


def _email(email: str) -> str:
    email = email.strip()
    if not email:
        raise ValueError("Govee account email is required")
    return email


def _token(value: object) -> str | None:
    return (value.strip() or None) if isinstance(value, str) else None
