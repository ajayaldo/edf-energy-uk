"""Small read-only client for EDF's Kraken GraphQL API."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
import time
from typing import Any

import aiohttp

from . import queries
from .const import API_URL

TOKEN_LIFETIME = 55 * 60
# The token itself is missing, invalid or expired. KT-CT-1111 is not listed: it
# means one field is not available to customers, and a new token won't help.
TOKEN_ERRORS = {"KT-CT-1112", "KT-CT-1124", "KT-CT-1139", "KT-CT-1143"}
LOGIN_ERRORS = {"KT-CT-1134", "KT-CT-1135", "KT-CT-1138", "KT-CT-1139", "KT-CT-1143"}


class EdfError(Exception):
    """EDF could not be reached or gave an unusable answer."""


class EdfAuthError(EdfError):
    """EDF refused the login."""


@dataclass
class Result:
    """Whatever data came back, plus the errors for the parts that did not."""

    data: dict[str, Any]
    errors: list[dict[str, str]] = field(default_factory=list)


def _errors(body: dict) -> list[dict[str, str]]:
    return [
        {
            "field": ".".join(str(p) for p in err.get("path") or []),
            "code": (err.get("extensions") or {}).get("errorCode", ""),
            "message": err.get("message", ""),
        }
        for err in body.get("errors") or []
    ]


class EdfClient:
    """Signs in, keeps the token fresh and runs queries."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        email: str,
        password: str,
        refresh_token: str | None = None,
        refresh_expires: int | None = None,
        on_refresh_token: Callable[[str, int | None], None] | None = None,
    ) -> None:
        self._session = session
        self._email = email
        self._password = password
        self._refresh_token = refresh_token
        self._refresh_expires = refresh_expires
        self._on_refresh_token = on_refresh_token
        self._token: str | None = None
        self._token_until = 0.0
        self._login_lock = asyncio.Lock()
        self._slots = asyncio.Semaphore(3)

    async def _post(self, query: str, variables: dict, token: str | None) -> dict:
        headers = {"Authorization": token} if token else {}
        try:
            async with self._slots, self._session.post(
                API_URL,
                json={"query": query, "variables": variables},
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=30),
            ) as resp:
                if resp.status == 429:
                    raise EdfError("EDF asked us to slow down (HTTP 429)")
                if resp.status >= 500:
                    raise EdfError(f"EDF server error (HTTP {resp.status})")
                body = await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            raise EdfError(f"Could not reach EDF: {type(err).__name__}") from err
        if not isinstance(body, dict):
            raise EdfError("EDF sent an unexpected answer")
        return body

    async def _login_with(self, credentials: dict[str, str]) -> None:
        body = await self._post(queries.LOGIN, {"input": credentials}, None)
        result = (body.get("data") or {}).get("obtainKrakenToken")
        if not result:
            errors = _errors(body)
            text = "; ".join(f"{e['message']} {e['code']}".strip() for e in errors)
            if not errors or any(e["code"] in LOGIN_ERRORS for e in errors):
                raise EdfAuthError(text or "EDF refused the login")
            raise EdfError(text)
        self._token = result["token"]
        self._token_until = time.time() + TOKEN_LIFETIME
        if refresh := result.get("refreshToken"):
            self._refresh_token = refresh
            self._refresh_expires = result.get("refreshExpiresIn")
            if self._on_refresh_token:
                self._on_refresh_token(refresh, self._refresh_expires)

    async def login(self, rejected: str | None = None) -> str:
        """Return a valid token. Prefers the refresh token over the password."""
        async with self._login_lock:
            if self._token and self._token != rejected and time.time() < self._token_until:
                return self._token
            if self._refresh_token and (self._refresh_expires or 0) > time.time() + 60:
                try:
                    await self._login_with({"refreshToken": self._refresh_token})
                    return self._token
                except EdfAuthError:
                    self._refresh_token = None
            await self._login_with({"email": self._email, "password": self._password})
            return self._token

    async def query(self, query: str, variables: dict | None = None) -> Result:
        """Run a query, keeping any partial data EDF returns."""
        token = await self.login()
        body = await self._post(query, variables or {}, token)
        errors = _errors(body)
        if any(e["code"] in TOKEN_ERRORS for e in errors):
            token = await self.login(rejected=token)
            body = await self._post(query, variables or {}, token)
            errors = _errors(body)
        return Result(body.get("data") or {}, errors)
