"""Zertifikatspruefung und Browserstart gegen einen lokalen HTTPS-Server."""

from __future__ import annotations

import asyncio
import datetime
import io
import ipaddress
import json
import os
import ssl
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from PIL import Image
from textual.widgets import Checkbox

from c2pa_scanner import __main__ as cli
from c2pa_scanner.app import C2paScannerApp
from c2pa_scanner.domain.models import ImageFinding, Verdict
from c2pa_scanner.i18n import load_locale, t
from c2pa_scanner.infrastructure import browser
from c2pa_scanner.infrastructure.browser import PageRenderer, SandboxBlockedError
from c2pa_scanner.infrastructure.proxy_detect import probe_proxy
from c2pa_scanner.infrastructure.settings import JsonSettingsStore
from c2pa_scanner.infrastructure.tls import CertificateError, httpx_verify, is_certificate_error
from c2pa_scanner.screens.settings_screen import SettingsScreen
from c2pa_scanner.services.preview_service import PreviewService
from c2pa_scanner.services.sitemap_scan import SitemapScanService


def _png() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (8, 8), "red").save(buffer, "PNG")
    return buffer.getvalue()


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 - Name von http.server vorgegeben
        base = f"{self.server.scheme}://{self.headers['Host']}"  # type: ignore[attr-defined]
        kind, body = {
            "/sitemap.xml": (
                "application/xml",
                f"<urlset><url><loc>{base}/seite</loc></url></urlset>".encode(),
            ),
            # Das Bild entsteht erst per Skript, die Regex-Suche findet es nicht.
            "/seite": (
                "text/html",
                b"<body><script>const i = new Image(); i.src = '/bi' + 'ld.png';"
                b"document.body.append(i)</script></body>",
            ),
            "/bild.png": ("image/png", _png()),
            "/umleitung": ("", b""),
        }.get(self.path, ("text/plain", b""))
        self.send_response(302 if self.path == "/umleitung" else 200 if body else 404)
        if self.path == "/umleitung":
            port = self.server.server_address[1]
            self.send_header("Location", f"{self.server.scheme}://127.0.0.1:{port}/seite")  # type: ignore[attr-defined]
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        """Kein Zugriffsprotokoll in der Testausgabe."""


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    scheme = "http"

    def handle_error(self, request: object, client_address: object) -> None:
        """Abgebrochene Handshakes sind hier der Normalfall."""


def _certificate(folder: Path) -> ssl.SSLContext:
    """Selbstsigniertes Zertifikat fuer localhost und 127.0.0.1."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.UTC)
    names = [x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName(names), critical=False)
        .sign(key, hashes.SHA256())
    )
    file = folder / "localhost.pem"
    file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        + certificate.public_bytes(serialization.Encoding.PEM)
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(file)
    return context


def _serve(context: ssl.SSLContext | None) -> Iterator[str]:
    server = _Server(("127.0.0.1", 0), _Handler)
    if context is not None:
        server.scheme = "https"
        # Der Handshake laeuft im Thread der Verbindung, sonst blockiert eine
        # unbenutzte Verbindung von Chromium den ganzen Server.
        server.socket = context.wrap_socket(
            server.socket, server_side=True, do_handshake_on_connect=False
        )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"{server.scheme}://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


@pytest.fixture(scope="module")
def https_url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    yield from _serve(_certificate(tmp_path_factory.mktemp("tls")))


@pytest.fixture(scope="module")
def http_url() -> Iterator[str]:
    yield from _serve(None)


async def _render(url: str, **options: bool) -> list[str]:
    async with PageRenderer(timeout=20, accept_consent=False, **options) as renderer:
        return await renderer.image_urls(url)


def _skip_without_chromium(exc: Exception) -> None:
    """Fehlt Chromium, wird lokal uebersprungen. In der CI ist das ein Fehler."""
    if "Executable doesn't exist" in str(exc) and not os.environ.get("CI"):
        pytest.skip("Chromium fehlt: python -m playwright install chromium")


@pytest.fixture
def chromium(http_url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Startbares Chromium fuer die Zertifikatstests.

    Sperrt das System die Sandbox, laufen sie ohne: geladen wird nur der lokale
    Testserver, und um die Sandbox geht es in test_chromium_starts_or_explains_why_not.
    """
    try:
        asyncio.run(_render(f"{http_url}/seite"))
    except SandboxBlockedError:
        monkeypatch.setattr(browser, "sandbox_enabled", lambda: False)
    except Exception as exc:
        _skip_without_chromium(exc)
        raise


def _scan(source: str, **options: bool) -> tuple[list[ImageFinding], list[str]]:
    findings: list[ImageFinding] = []
    logs: list[str] = []
    asyncio.run(
        SitemapScanService(rate_per_minute=0).scan(
            source,
            on_pages=lambda count: None,
            on_finding=findings.append,
            on_log=logs.append,
            **options,
        )
    )
    return findings, logs


def _local_sitemap(folder: Path, base: str, *paths: str) -> str:
    """Sitemap als Datei, damit erst die Seiten am Zertifikat scheitern."""
    file = folder / "sitemap.xml"
    entries = "".join(f"<url><loc>{base}{path}</loc></url>" for path in paths)
    file.write_text(f"<urlset>{entries}</urlset>", encoding="utf-8")
    return str(file)


def _assert_helpful(message: str) -> None:
    assert "Zertifikat ungültig" in message
    assert "--insecure" in message
    assert "Einstellungen" in message


class TestHttpx:
    def test_scan_rejects_the_certificate(self, https_url: str) -> None:
        with pytest.raises(CertificateError) as error:
            _scan(f"{https_url}/sitemap.xml")
        _assert_helpful(str(error.value))

    def test_discovery_reports_the_certificate(self, https_url: str) -> None:
        """Sonst hiesse es irrefuehrend, es gebe keine Sitemap."""
        with pytest.raises(CertificateError):
            _scan(https_url)

    def test_scan_without_verification(self, https_url: str) -> None:
        findings, logs = _scan(f"{https_url}/sitemap.xml", verify_tls=False)
        assert findings == []  # das Bild gibt es nur gerendert
        assert t("log.pages_found", count=1) in logs
        assert t("log.tls_off") in logs

    def test_no_warning_while_verifying(self, http_url: str) -> None:
        _, logs = _scan(f"{http_url}/sitemap.xml")
        assert t("log.tls_off") not in logs

    def test_pages_name_the_reason_and_the_hint_once(self, https_url: str, tmp_path: Path) -> None:
        _, logs = _scan(_local_sitemap(tmp_path, https_url, "/seite", "/seite?2"))
        failed = [line for line in logs if line.startswith("Seite fehlgeschlagen")]
        assert len(failed) == 2
        assert all("Zertifikat ungültig" in line for line in failed)
        assert logs.count(t("error.certificate_hint")) == 1

    def test_image_becomes_a_visible_error(self, https_url: str) -> None:
        async def check(verify_tls: bool) -> ImageFinding | None:
            async with httpx.AsyncClient(verify=httpx_verify(verify_tls)) as client:
                return await SitemapScanService()._check_image(
                    client, f"{https_url}/bild.png", https_url
                )

        rejected = asyncio.run(check(True))
        assert rejected is not None and rejected.error == t("error.certificate")
        accepted = asyncio.run(check(False))
        assert accepted is not None and accepted.verdict is Verdict.NO_C2PA

    def test_proxy_probe(self, https_url: str) -> None:
        url = f"{https_url.replace('127.0.0.1', 'localhost')}/umleitung"
        assert asyncio.run(probe_proxy(url)) is None
        detection = asyncio.run(probe_proxy(url, verify_tls=False))
        assert detection is not None and detection.host == "127.0.0.1"

    def test_app_image_download(self, https_url: str) -> None:
        async def download(insecure: bool) -> bytes | None:
            app = C2paScannerApp(insecure=insecure)
            async with app.run_test():
                return await app._fetch_image(f"{https_url}/bild.png")

        assert asyncio.run(download(False)) is None
        assert asyncio.run(download(True)) == _png()

    def test_command_line(
        self, https_url: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        argv = ["c2pa-scanner", "scan", f"{https_url}/sitemap.xml", "--accept-disclaimer"]
        monkeypatch.setattr(cli, "_enable_faulthandler", lambda: None)
        monkeypatch.setattr(cli, "_init_language", lambda: None)
        monkeypatch.setattr(sys, "argv", argv)
        assert cli.main() == 1
        _assert_helpful(capsys.readouterr().err)
        monkeypatch.setattr(sys, "argv", [*argv, "--insecure"])
        assert cli.main() == 0
        assert t("log.tls_off") in capsys.readouterr().err

    def test_other_connection_errors_stay_as_they_are(self) -> None:
        assert not is_certificate_error(httpx.ConnectError("All connection attempts failed"))
        assert not is_certificate_error(
            Exception("Page.goto: net::ERR_ABORTED at https://example.com/net::ERR_CERT_X")
        )


@pytest.mark.usefixtures("chromium")
class TestChromium:
    def test_rendering(self, https_url: str) -> None:
        with pytest.raises(CertificateError):
            asyncio.run(_render(f"{https_url}/seite"))
        images = asyncio.run(_render(f"{https_url}/seite", verify_tls=False))
        assert images == [f"{https_url}/bild.png"]

    def test_scan_with_rendering(self, https_url: str, tmp_path: Path) -> None:
        source = _local_sitemap(tmp_path, https_url, "/seite")
        findings, logs = _scan(source, render=True)
        assert findings == []
        assert any(
            line.startswith("Render fehlgeschlagen (Zertifikat ungültig") for line in logs
        )
        findings, _ = _scan(source, render=True, verify_tls=False)
        assert [finding.image_url for finding in findings] == [f"{https_url}/bild.png"]

    def test_page_preview(self, https_url: str, tmp_path: Path) -> None:
        async def capture(**options: bool) -> tuple[bytes | None, list[str]]:
            errors: list[str] = []
            service = PreviewService(cache_dir=tmp_path, accept_consent=False, **options)
            try:
                data = await service.capture(f"{https_url}/seite", on_error=errors.append)
            finally:
                await service.close()
            return data, errors

        data, errors = asyncio.run(capture(verify_tls=False))
        assert data is not None and errors == []
        # Die ungeprueft entstandene Aufnahme darf nicht aus dem Zwischenspeicher kommen.
        data, errors = asyncio.run(capture())
        assert data is None
        assert len(errors) == 1
        _assert_helpful(errors[0])


class TestSetting:
    @pytest.mark.parametrize(
        ("stored", "expected"),
        [({}, True), ({"verify_tls": True}, True), ({"verify_tls": False}, False),
         ({"verify_tls": None}, True)],
    )
    def test_only_an_explicit_false_switches_it_off(
        self, stored: dict[str, object], expected: bool
    ) -> None:
        JsonSettingsStore().save(stored)
        assert C2paScannerApp()._verify_tls is expected
        assert C2paScannerApp(insecure=True)._verify_tls is False

    @pytest.mark.parametrize("insecure", [False, True])
    def test_dialog_saves_the_checkbox_and_never_the_switch(self, insecure: bool) -> None:
        store = JsonSettingsStore()
        store.save({"theme": "textual-dark"})  # Datei aus der Zeit vor der Einstellung

        async def save(app: C2paScannerApp, toggle: bool) -> None:
            async with app.run_test(size=(120, 50)) as pilot:
                app.push_screen(
                    SettingsScreen(store.load(), lang="de"), callback=app._on_settings_closed
                )
                await pilot.pause()
                box = app.screen.query_one("#set-verify-tls", Checkbox)
                if toggle:
                    box.value = not box.value
                await pilot.press("ctrl+s")
                await pilot.pause()

        app = C2paScannerApp(insecure=insecure)
        asyncio.run(save(app, toggle=False))
        assert json.loads(store.path.read_text(encoding="utf-8"))["verify_tls"] is True
        assert app._verify_tls is not insecure

        app = C2paScannerApp(insecure=insecure)
        asyncio.run(save(app, toggle=True))
        assert store.load()["verify_tls"] is False
        assert app._verify_tls is False


def test_chromium_starts_or_explains_why_not(http_url: str) -> None:
    """Startet Chromium wirklich, mit denselben Optionen wie im Betrieb.

    Zwei Ausgaenge sind zulaessig: die Seite wird gerendert, oder das System sperrt
    die Sandbox und genau das wird verstaendlich gemeldet.
    """
    try:
        images = asyncio.run(_render(f"{http_url}/seite"))
    except SandboxBlockedError as exc:
        assert sys.platform.startswith("linux")
        assert str(exc) == t("error.sandbox")
        return
    except Exception as exc:
        _skip_without_chromium(exc)
        raise
    assert images == [f"{http_url}/bild.png"]


@pytest.mark.parametrize("lang", ["de", "en"])
@pytest.mark.parametrize("text", ["Chromium sandboxing failed!", "FATAL: No usable sandbox!"])
def test_blocked_sandbox_is_explained_and_not_bypassed(
    lang: str, text: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from playwright.async_api import BrowserType

    load_locale(lang)
    launches: list[dict[str, object]] = []
    monkeypatch.setattr(browser, "sandbox_enabled", lambda: True)

    async def launch(self: object, **options: object) -> None:
        launches.append(options)
        raise RuntimeError(f"BrowserType.launch: {text}\nchromiumSandbox: false")

    monkeypatch.setattr(BrowserType, "launch", launch)

    with pytest.raises(SandboxBlockedError) as error:
        asyncio.run(_render("https://example.com/"))
    message = str(error.value)
    assert "Google Chrome" in message
    assert "apparmor-userns-restrictions.md" in message
    assert "chromiumSandbox" not in message

    async def capture() -> list[str]:
        errors: list[str] = []
        service = PreviewService(cache_dir=tmp_path)
        assert await service.capture("https://example.com/", on_error=errors.append) is None
        await service.close()
        return errors

    assert asyncio.run(capture()) == [message]
    assert [options["chromium_sandbox"] for options in launches] == [True, True]


def test_other_launch_errors_stay_as_they_are(monkeypatch: pytest.MonkeyPatch) -> None:
    from playwright.async_api import BrowserType

    async def launch(self: object, **options: object) -> None:
        raise RuntimeError("Executable doesn't exist")

    monkeypatch.setattr(BrowserType, "launch", launch)
    with pytest.raises(RuntimeError, match="Executable"):
        asyncio.run(_render("https://example.com/"))
