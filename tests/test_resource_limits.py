"""Praeparierte Antworten duerfen weder Speicher noch Laufzeit sprengen."""

from __future__ import annotations

import asyncio
import gzip
import time
from collections.abc import Callable

import httpx
import pytest

from c2pa_scanner.app import C2paScannerApp
from c2pa_scanner.domain.models import ImageFinding, Verdict
from c2pa_scanner.infrastructure import browser, consent
from c2pa_scanner.infrastructure.c2pa_reader import _read_xmp_exif
from c2pa_scanner.infrastructure.robots import RobotsChecker
from c2pa_scanner.infrastructure.sitemap import load_sitemap
from c2pa_scanner.infrastructure.web import extract_image_urls_from_html, fetch_page_images
from c2pa_scanner.services.sitemap_scan import SitemapScanService

_URL = "https://example.com/sitemap.xml"
_LIMIT = 10_000
_PADDING = " " * (3 * _LIMIT)


def _seconds(action: Callable[[], object]) -> float:
    start = time.perf_counter()
    action()
    return time.perf_counter() - start


class TestRuntime:
    def test_robots_pattern(self) -> None:
        checker = RobotsChecker()
        checker._parse(f"User-agent: *\nDisallow: /{'*a' * 4}*b\n")
        url = f"https://example.com/{'a' * 220}"
        assert _seconds(lambda: checker.is_allowed(url)) < 1

    def test_image_url_search(self) -> None:
        html = f'<div data-x="{"/" * 40_000}"></div>'
        assert _seconds(lambda: extract_image_urls_from_html(html, _URL)) < 1

    def test_creator_tool(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._xmp(monkeypatch, "CreatorTool>" + " " * 2_500)
        assert _seconds(lambda: _read_xmp_exif(b"")) < 1

    @pytest.mark.parametrize(
        ("xmp", "expected"),
        [
            ("<xmp:CreatorTool>\n Firefly 3 \n</xmp:CreatorTool>", "Firefly 3"),
            ("<x xmp:CreatorTool='Midjourney' />", "Midjourney"),
            ("<xmp:CreatorTool></xmp:CreatorTool><x xmp:CreatorTool=\"GIMP\"/>", "GIMP"),
            ("<xmp:CreatorTool>abgeschnitten", None),
        ],
    )
    def test_creator_tool_values(
        self, xmp: str, expected: str | None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._xmp(monkeypatch, xmp)
        assert _read_xmp_exif(b"") == (None, expected)

    @staticmethod
    def _xmp(monkeypatch: pytest.MonkeyPatch, xmp: str) -> None:
        from PIL import Image

        image = Image.new("RGB", (1, 1))
        image.info["xmp"] = xmp
        monkeypatch.setattr(Image, "open", lambda source: image)


def _get(content: bytes, action: Callable[[httpx.AsyncClient], object], **headers: str) -> object:
    """Fuehrt action mit einem Client aus, der auf jede Anfrage content liefert."""

    async def scenario() -> object:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, content=content, headers=headers)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await action(client)  # type: ignore[misc]

    return asyncio.run(scenario())


class TestSizeLimit:
    def test_sitemap(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            "c2pa_scanner.infrastructure.sitemap.SITEMAP_LIMIT", _LIMIT, raising=False
        )
        body = gzip.compress(f"<urlset>{_PADDING}</urlset>".encode())
        assert len(body) < _LIMIT
        with pytest.raises(Exception, match="Antwort größer als"):
            _get(body, lambda client: load_sitemap(client, _URL), **{"content-encoding": "gzip"})

    def test_page(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("c2pa_scanner.infrastructure.web.PAGE_LIMIT", _LIMIT, raising=False)
        with pytest.raises(Exception, match="Antwort größer als"):
            _get(
                _PADDING.encode(),
                lambda client: fetch_page_images(client, _URL),
                **{"content-type": "text/html"},
            )

    def test_image_becomes_a_visible_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            "c2pa_scanner.services.sitemap_scan.IMAGE_LIMIT", _LIMIT, raising=False
        )
        finding = _get(
            _PADDING.encode(),
            lambda client: SitemapScanService()._check_image(client, _URL, _URL),
        )
        assert isinstance(finding, ImageFinding)
        assert finding.verdict is Verdict.ERROR
        assert finding.error is not None and finding.error.startswith("Antwort größer als")

    def test_robots_uses_the_beginning_and_says_so(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            "c2pa_scanner.infrastructure.robots.ROBOTS_LIMIT", _LIMIT, raising=False
        )
        checker = RobotsChecker()
        logs: list[str] = []
        body = "User-agent: *\nDisallow: /a\n" + "Disallow: /xyz\n" * _LIMIT
        _get(body.encode(), lambda client: checker.load(client, _URL, logs.append))
        assert not checker.is_allowed("https://example.com/a")
        assert len(checker._rules) < _LIMIT
        assert checker.is_allowed("https://example.com/x")  # keine angeschnittene Regel
        assert any("robots.txt ist größer" in line for line in logs)

    def test_redirect_body_is_not_loaded(self) -> None:
        read = 0

        class Body(httpx.AsyncByteStream):
            async def __aiter__(self):  # type: ignore[no-untyped-def]
                nonlocal read
                for _ in range(100):
                    read += 1
                    yield b"x"

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/ziel":
                return httpx.Response(
                    200, html='<img src="b.jpg">'
                )
            return httpx.Response(302, headers={"location": "/ziel"}, stream=Body())

        async def scenario() -> list[str]:
            transport = httpx.MockTransport(handler)
            async with httpx.AsyncClient(transport=transport, follow_redirects=True) as client:
                return await fetch_page_images(client, "https://example.com/start/")

        assert asyncio.run(scenario()) == ["https://example.com/b.jpg"]
        assert read == 0

    def test_preview_cache_is_bounded(self) -> None:
        cache = C2paScannerApp()._preview_cache
        block = bytes(30 * 1024 * 1024)
        for index in range(6):
            cache[str(index)] = block
        assert cache.get("0") is None
        assert cache.get("5") is not None


class _HangingPage:
    """Seite, deren Skripte nie fertig werden."""

    async def goto(self, url: str, **kwargs: object) -> None:
        """Die Navigation selbst gelingt."""

    async def evaluate(self, script: str) -> object:
        return await asyncio.Event().wait()

    async def close(self) -> None:
        await asyncio.sleep(3)

    async def new_page(self, **kwargs: object) -> _HangingPage:
        return self


class TestDeadlines:
    def test_consent_gives_up(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(consent, "_SCRIPT_BUDGET_MS", 10, raising=False)
        monkeypatch.setattr(consent, "_SETTLE_MS", 10)
        run = asyncio.wait_for(consent.accept_consent(_HangingPage(), timeout_ms=10), 3)
        assert asyncio.run(run) == ""

    def test_rendering_gives_up(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(browser, "_COLLECT_SECONDS", 0.01, raising=False)
        monkeypatch.setattr(browser, "_CLOSE_SECONDS", 0.01, raising=False)
        renderer = browser.PageRenderer(timeout=1, accept_consent=False)
        renderer._browser = _HangingPage()
        start = time.perf_counter()
        with pytest.raises(TimeoutError):
            asyncio.run(asyncio.wait_for(renderer.image_urls(_URL), 3))
        assert time.perf_counter() - start < 2


def test_browser_starts_with_sandbox(monkeypatch: pytest.MonkeyPatch) -> None:
    from playwright.async_api import BrowserType

    options: list[dict[str, object]] = []

    async def launch(self: object, **kwargs: object) -> None:
        options.append(kwargs)

    monkeypatch.setattr(BrowserType, "launch", launch)
    monkeypatch.setattr("os.geteuid", lambda: 1000, raising=False)

    async def scenario() -> None:
        async with browser.PageRenderer(timeout=1):
            pass

    asyncio.run(scenario())
    assert options[0]["chromium_sandbox"] is True
    assert "--no-sandbox" not in str(options[0]["args"])
