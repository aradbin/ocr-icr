"""HTTP calls to the identity provider (ADR 0026).

urllib3 directly, not requests or httpx (no certifi at runtime, plan §2 item 3c). Only the
configured IdP is called: HTTPS with certificate checks (the system store or the bank's CA file),
no redirects, no proxies from the environment, short timeouts and a size cap on responses.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final, Protocol
from urllib.parse import quote_plus, urlsplit

import urllib3

from ocricr.api.oidc.tokens import LoginError

MAX_RESPONSE_BYTES: Final = 1_048_576


class Transport(Protocol):
    def get_json(self, url: str) -> dict[str, Any]: ...

    def post_form(
        self, url: str, form: Mapping[str, str], auth: tuple[str, str]
    ) -> dict[str, Any]: ...


class Urllib3Transport:
    def __init__(
        self,
        *,
        ca_file: Path | None = None,
        timeout_seconds: float = 5.0,
        allow_http: bool = False,
        max_bytes: int = MAX_RESPONSE_BYTES,
    ) -> None:
        """``allow_http`` is for tests against a local provider only; settings refuse it in
        production."""
        self._pool = urllib3.PoolManager(
            cert_reqs="CERT_REQUIRED",
            ca_certs=str(ca_file) if ca_file else None,
            retries=False,
            timeout=urllib3.Timeout(connect=timeout_seconds, read=timeout_seconds),
        )
        self._allow_http = allow_http
        self._max = max_bytes

    def _check_url(self, url: str) -> None:
        scheme = urlsplit(url).scheme
        if scheme != "https" and not (self._allow_http and scheme == "http"):
            raise LoginError("idp_url_insecure")

    def _request(self, method: str, url: str, **kwargs: Any) -> dict[str, Any]:
        self._check_url(url)
        try:
            response = self._pool.request(
                method, url, redirect=False, preload_content=False, **kwargs
            )
            try:
                body = response.read(self._max + 1)
                if len(body) > self._max or response.status != 200:
                    response.close()  # don't keep a connection with unread data
            finally:
                response.release_conn()
        except urllib3.exceptions.HTTPError:
            raise LoginError("idp_unreachable") from None
        if len(body) > self._max:
            raise LoginError("idp_response_too_large")
        if response.status != 200:
            raise LoginError("idp_error_response")
        try:
            data = json.loads(body)
        except (ValueError, UnicodeDecodeError):
            raise LoginError("idp_response_invalid") from None
        if not isinstance(data, dict):
            raise LoginError("idp_response_invalid")
        return data

    def close(self) -> None:
        self._pool.clear()

    def get_json(self, url: str) -> dict[str, Any]:
        return self._request("GET", url, headers={"Accept": "application/json"})

    def post_form(self, url: str, form: Mapping[str, str], auth: tuple[str, str]) -> dict[str, Any]:
        headers = urllib3.make_headers(
            basic_auth=f"{_form_escape(auth[0])}:{_form_escape(auth[1])}"
        )
        headers["Accept"] = "application/json"
        return self._request(
            "POST", url, fields=dict(form), encode_multipart=False, headers=headers
        )


def _form_escape(value: str) -> str:
    """client_secret_basic: id and secret are form-urlencoded before Basic (RFC 6749 §2.3.1)."""
    return quote_plus(value)
