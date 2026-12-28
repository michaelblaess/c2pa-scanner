"""Adressen aus Sitemap, robots.txt und HTML: nur http(s), und eine kaputte stoert nicht."""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest

from c2pa_scanner.infrastructure.browser import PageRenderer
from c2pa_scanner.infrastructure.sitemap import load_sitemap
from c2pa_scanner.infrastructure.web import extract_image_urls_from_html
from c2pa_scanner.services.preview_service import PreviewService

_LOCAL = ["C:\\temp\\x.xml", "/etc/x.xml", "\\\\host\\share\\x.xml", "//host/share/x.xml",
          "file:///C:/x.xml", "file://host/share/x.xml"]


def _load(routes: dict[str, str], source: str) -> tuple[list[str], list[str]]:
    logs: list[str] = []

    async def scenario() -> list[str]:
        def handler(request: httpx.Request) -> httpx.Response:
            body = routes.get(str(request.url))
            return httpx.Response(404 if body is None else 200, text=body or "")

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await load_sitemap(client, source, on_log=logs.append)

    return asyncio.run(scenario()), logs


@pytest.mark.parametrize("loc", _LOCAL)
@pytest.mark.parametrize("remote", [True, False])
def test_nested_sitemap_never_opens_a_file(
    loc: str, remote: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    index = f"<sitemapindex><sitemap><loc>{loc}</loc></sitemap></sitemapindex>"
    source = "https://example.com/sitemap.xml"
    if not remote:
        source = str(tmp_path / "sitemap.xml")
        Path(source).write_text(index, encoding="utf-8")
    opened: list[str] = []
    read_text = Path.read_text

    def record(self: Path, *args: object, **kwargs: object) -> str:
        if str(self) != source:
            opened.append(str(self))
            raise OSError("gesperrt")
        return read_text(self, encoding="utf-8")

    monkeypatch.setattr(Path, "read_text", record)
    pages, logs = _load({source: index}, source)
    assert opened == []
    assert pages == []
    assert any("1 Einträge der Sitemap übersprungen" in line for line in logs)


@pytest.mark.parametrize("loc", [*_LOCAL, "javascript:alert(1)", "https://", "http://["])
def test_page_entries_are_web_addresses_only(loc: str) -> None:
    urlset = (
        f"<urlset><url><loc>{loc}</loc></url>"
        "<url><loc>HTTPS://example.com/a</loc></url></urlset>"
    )
    pages, _ = _load({"https://example.com/sitemap.xml": urlset}, "https://example.com/sitemap.xml")
    assert pages == ["HTTPS://example.com/a"]


def test_failed_nested_sitemap_is_reported() -> None:
    index = "<sitemapindex><sitemap><loc>https://example.com/b.xml</loc></sitemap></sitemapindex>"
    _, logs = _load({"https://example.com/a.xml": index}, "https://example.com/a.xml")
    assert any("https://example.com/b.xml" in line for line in logs)


class _FakePage:
    def __init__(self) -> None:
        self.visited: list[str] = []

    async def goto(self, url: str, **kwargs: object) -> None:
        self.visited.append(url)

    async def evaluate(self, script: str) -> list[str]:
        return ["http://[", "file:///C:/x.png", "/a.png"]

    async def close(self) -> None:
        """Nichts zu schliessen."""


class _FakeBrowser:
    def __init__(self) -> None:
        self.page = _FakePage()

    async def new_page(self, **kwargs: object) -> _FakePage:
        return self.page


def _render(url: str) -> tuple[list[str], list[str]]:
    renderer = PageRenderer(timeout=1, accept_consent=False)
    renderer._browser = _FakeBrowser()
    images = asyncio.run(renderer.image_urls(url))
    return images, renderer._browser.page.visited


@pytest.mark.parametrize("url", _LOCAL)
def test_browser_opens_web_addresses_only(url: str, tmp_path: Path) -> None:
    assert _render(url) == ([], [])

    service = PreviewService(cache_dir=tmp_path)
    service._browser = _FakeBrowser()
    assert asyncio.run(service.capture(url)) is None
    assert service._browser.page.visited == []


def test_browser_skips_only_the_broken_image() -> None:
    url = "https://example.com/"
    assert _render(url) == (["https://example.com/a.png"], [url])


@pytest.mark.parametrize(
    "broken",
    ['<img src="http://[">', '<a href="http://[">x</a>', '<p style="url(http://[/x.png)">'],
)
def test_broken_url_does_not_drop_the_page(broken: str) -> None:
    html = f'{broken}<img src="/a.jpg">'
    assert extract_image_urls_from_html(html, "https://example.com/") == [
        "https://example.com/a.jpg"
    ]


def test_control_character_in_image_url_is_encoded() -> None:
    urls = extract_image_urls_from_html('<img src="/a\x1b.jpg">', "https://example.com/")
    assert urls == ["https://example.com/a%1B.jpg"]
