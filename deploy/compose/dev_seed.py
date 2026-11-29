"""Seed the development stack through its own API (step 18d): no direct database writes.

    uv run python deploy/compose/dev_seed.py [--count 6] [--secrets deploy/compose/secrets]

Signs in through Keycloak's login form as the synthetic users of ``dev/realm.json``, exactly as a
browser would (authorization code with PKCE, cookies, CSRF header), then:

1. ``config1`` submits the demo form (``forms/demo-aof``) for publishing;
2. ``config2`` approves it (maker-checker, ADR 0029);
3. ``operator1`` uploads a batch of synthetic forms from ``synthgen`` (each a multi-page TIFF)
   and submits it, then waits until every file is decoded.

Safe to run again: a form that is already published is not submitted twice. Everything uploaded
is synthetic (``synthgen``); nothing here may ever point at real forms.
"""

from __future__ import annotations

import argparse
import contextlib
import html
import http.client
import io
import json
import re
import socket
import ssl
import subprocess
import sys
import tempfile
import time
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode, urljoin, urlsplit

from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
APP = "https://localhost:8443"
FORM_DIR = ROOT / "forms" / "demo-aof"
LOGIN_FORM = re.compile(r'<form[^>]*\bid="kc-form-login"[^>]*\baction="([^"]+)"', re.S)


class SeedError(Exception):
    pass


class Browser:
    """Just enough of a browser: TLS against our CA, cookies per host, redirects. ``localhost``
    and ``*.localhost`` connect to this machine, as browsers do (RFC 6761)."""

    def __init__(self, ca: Path) -> None:
        self.tls = ssl.create_default_context(cafile=str(ca))
        self.cookies: dict[str, dict[str, str]] = {}
        self.csrf = ""

    def _connection(self, host: str, port: int) -> http.client.HTTPSConnection:
        connection = http.client.HTTPSConnection(host, port, context=self.tls, timeout=60)
        if host == "localhost" or host.endswith(".localhost"):
            raw = socket.create_connection(("127.0.0.1", port), timeout=60)
            connection.sock = self.tls.wrap_socket(raw, server_hostname=host)
        return connection

    def request(
        self,
        method: str,
        url: str,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, str, bytes]:
        """Follows redirects (as GET); returns status, final URL and body."""
        for _ in range(10):
            parts = urlsplit(url)
            if parts.scheme != "https" or parts.hostname is None:
                raise SeedError(f"refusing a non-https URL: {parts.scheme}://{parts.hostname}")
            host, port = parts.hostname, parts.port or 443
            sent = dict(headers or {})
            jar = self.cookies.get(host, {})
            if jar:
                sent["Cookie"] = "; ".join(f"{k}={v}" for k, v in jar.items())
            if method != "GET" and self.csrf and host == "localhost":
                sent["X-CSRF-Token"] = self.csrf
            connection = self._connection(host, port)
            try:
                path = parts.path + (f"?{parts.query}" if parts.query else "")
                connection.request(method, path or "/", body=body, headers=sent)
                response = connection.getresponse()
                data = response.read()
                for header in response.headers.get_all("Set-Cookie") or []:
                    for name, morsel in SimpleCookie(header).items():
                        if morsel["max-age"] == "0" or not morsel.value:
                            self.cookies.setdefault(host, {}).pop(name, None)
                        else:
                            self.cookies.setdefault(host, {})[name] = morsel.value
                location = response.getheader("Location")
            finally:
                connection.close()
            if response.status in (301, 302, 303, 307) and location:
                url = urljoin(url, location)
                method, body, headers = "GET", None, None
                continue
            return response.status, url, data
        raise SeedError("too many redirects")

    def sign_in(self, username: str, password: str) -> dict[str, Any]:
        status, url, page = self.request("GET", f"{APP}/api/v1/auth/login")
        found = LOGIN_FORM.search(page.decode("utf-8", "replace"))
        if status != 200 or found is None:
            raise SeedError(f"no Keycloak login form (HTTP {status})")
        form = urlencode({"username": username, "password": password, "credentialId": ""})
        status, url, _ = self.request(
            "POST",
            urljoin(url, html.unescape(found.group(1))),
            form.encode(),
            {"Content-Type": "application/x-www-form-urlencoded"},
        )
        if status != 200 or not url.startswith(f"{APP}/api/v1/auth/callback"):
            raise SeedError(f"sign-in of {username} failed (HTTP {status})")
        session: dict[str, Any] = self.api("GET", "/api/v1/auth/session")
        self.csrf = session["csrf_token"]
        return session

    def api(
        self,
        method: str,
        path: str,
        payload: Any = None,
        *,
        raw: bytes | None = None,
        headers: dict[str, str] | None = None,
        expect: tuple[int, ...] = (200, 201),
    ) -> Any:
        sent = dict(headers or {})
        body = raw
        if payload is not None:
            body = json.dumps(payload).encode()
            sent["Content-Type"] = "application/json"
        status, _, data = self.request(method, f"{APP}{path}", body, sent)
        if status not in expect:
            code = ""
            with contextlib.suppress(ValueError, AttributeError):
                code = str(json.loads(data).get("code", ""))
            raise SeedError(f"{method} {path}: HTTP {status} {code}")
        return json.loads(data) if data else None


def _bundle() -> dict[str, Any]:
    """The demo form as ``ocricr-admin formdef bundle`` packs it for ``POST /api/v1/forms``."""
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "bundle.json"
        subprocess.run(  # noqa: S603 - our own CLI with fixed arguments
            [
                sys.executable, "-m", "ocricr.admin.cli", "formdef", "bundle", str(FORM_DIR),
                "--out", str(target),
            ],
            check=True,
            capture_output=True,
        )  # fmt: skip
        bundle: dict[str, Any] = json.loads(target.read_text(encoding="utf-8"))
        return bundle


def publish_demo_form(maker: Browser, checker: Browser) -> str:
    bundle = _bundle()
    form_id = re.search(r"^form_id:\s*(\S+)", bundle["definition_yaml"], re.M)
    version = re.search(r"^version:\s*\"?([^\s\"]+)", bundle["definition_yaml"], re.M)
    if form_id is None or version is None:
        raise SeedError("form_id or version missing from the demo form")
    for form in maker.api("GET", "/api/v1/forms"):
        same = (form["form_id"], form["version"]) == (form_id.group(1), version.group(1))
        if same and form["status"] == "published":
            print(f"form {form_id.group(1)} {version.group(1)} already published")  # noqa: T201
            return form_id.group(1)
    change = maker.api(
        "POST", "/api/v1/forms", {**bundle, "reason": "Development seed: the demo form"}
    )
    checker.api("POST", f"/api/v1/change-requests/form-publish/{change['id']}/approve")
    print(f"form {form_id.group(1)} {version.group(1)} published (change {change['id']})")  # noqa: T201
    return form_id.group(1)


def synthetic_tiffs(count: int, seed: int, workdir: Path) -> list[tuple[str, bytes]]:
    out = workdir / "synth"
    subprocess.run(  # noqa: S603 - our own generator with fixed arguments
        [
            sys.executable, "-m", "synthgen.cli", "generate", "--form", str(FORM_DIR),
            "--count", str(count), "--seed", str(seed), "--out", str(out),
        ],
        check=True,
        capture_output=True,
    )  # fmt: skip
    files = []
    for item in sorted((out / "items").iterdir()):
        pages = [Image.open(p) for p in sorted(item.glob("page-*.jpg"))]
        buffer = io.BytesIO()
        pages[0].save(
            buffer, format="TIFF", save_all=True, append_images=pages[1:], compression="jpeg"
        )
        files.append((f"{item.name}.tif", buffer.getvalue()))
    return files


def upload_batch(operator: Browser, form_id: str, files: list[tuple[str, bytes]]) -> str:
    batch = operator.api("POST", "/api/v1/batches", {"form_hint": form_id})
    for name, data in files:
        operator.api(
            "POST",
            f"/api/v1/batches/{batch['id']}/files",
            raw=data,
            headers={"Content-Type": "application/octet-stream", "X-File-Name": quote(name)},
        )
    operator.api("POST", f"/api/v1/batches/{batch['id']}/submit")
    deadline = time.monotonic() + 300
    while True:
        detail = operator.api("GET", f"/api/v1/batches/{batch['id']}")
        states = [u["status"] for u in detail["uploads"]]
        if any(s in ("rejected", "failed") for s in states):
            raise SeedError(f"uploads not decoded: {states}")
        if states and all(s == "decoded" for s in states):
            break
        if time.monotonic() > deadline:
            raise SeedError(f"uploads still not decoded after 5 minutes: {states}")
        time.sleep(2)
    print(f"batch {batch['id']}: {len(files)} synthetic forms uploaded and decoded")  # noqa: T201
    return str(batch["id"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument(
        "--count", type=int, default=6, choices=range(101), metavar="0-100",
        help="synthetic forms to upload; 0 publishes the form only (the end-to-end test)",
    )  # fmt: skip
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--secrets", type=Path, default=ROOT / "deploy" / "compose" / "secrets")
    args = parser.parse_args(argv)
    ca = args.secrets / "ca.crt"
    password = (args.secrets / "dev_password").read_text(encoding="ascii").strip()
    users = {name: Browser(ca) for name in ("config1", "config2", "operator1")}
    try:
        for name, browser in users.items():
            browser.sign_in(name, password)
        form_id = publish_demo_form(users["config1"], users["config2"])
        if args.count:
            with tempfile.TemporaryDirectory() as tmp:
                files = synthetic_tiffs(args.count, args.seed, Path(tmp))
            upload_batch(users["operator1"], form_id, files)
    except SeedError as exc:
        sys.stderr.write(f"seed failed: {exc}\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
