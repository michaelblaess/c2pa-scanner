"""Texte der gescannten Seite duerfen weder Markup noch Terminalbefehle ausloesen."""

from __future__ import annotations

import asyncio
import os
import re
import webbrowser
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest
from textual.content import Content
from textual.pilot import Pilot
from textual_widgets import LogMessage

from c2pa_scanner.__main__ import _print_findings
from c2pa_scanner.app import C2paScannerApp
from c2pa_scanner.domain.models import ImageFinding, Verdict
from c2pa_scanner.infrastructure.history import HistoryEntry
from c2pa_scanner.infrastructure.proxy_detect import ProxyDetection
from c2pa_scanner.screens.c2pa_details import C2paDetailsScreen
from c2pa_scanner.screens.history_screen import HistoryScreen
from c2pa_scanner.screens.proxy_warning import ProxyWarningScreen
from c2pa_scanner.widgets.findings_table import FindingsTable
from c2pa_scanner.widgets.preview_panel import PreviewPanel

_CLICK = "[@click=app.bell]Klick[/]"
_ESCAPES = "a\x1b]0;x\x07b\x9bc\x7fd"
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def _finding(text: str) -> ImageFinding:
    return ImageFinding(
        image_url=f"https://example.com/{text}.jpg",
        page_url=f"https://example.com/?{text}",
        has_c2pa=True,
        digital_source_type=None,
        verdict=Verdict.C2PA_OTHER,
        generator=text,
    )


def _show(action: Callable[[C2paScannerApp, Pilot[None]], object]) -> tuple[str, set[str]]:
    """Startet die App, fuehrt action aus und liest Text und Klick-Aktionen vom Bildschirm."""

    async def scenario() -> tuple[str, set[str]]:
        app = C2paScannerApp()
        app._ask_disclaimer = lambda: None
        async with app.run_test(size=(220, 50)) as pilot:
            await pilot.pause()
            result = action(app, pilot)
            if isinstance(result, Awaitable):
                await result
            for _ in range(5):
                await pilot.pause()
            lines: list[str] = []
            clicks: set[str] = set()
            for strip in app.screen._compositor.render_strips(app.size):
                lines.append("".join(segment.text for segment in strip))
                clicks.update(
                    str(segment.style.meta["@click"])
                    for segment in strip
                    if segment.style and "@click" in segment.style.meta
                )
            return "\n".join(lines), clicks

    return asyncio.run(scenario())


def _table(text: str) -> Callable[[C2paScannerApp, Pilot[None]], object]:
    return lambda app, _: app.query_one("#results", FindingsTable).add_finding(_finding(text))


def _preview(text: str) -> Callable[[C2paScannerApp, Pilot[None]], object]:
    return lambda app, _: app.query_one("#preview", PreviewPanel).show_bytes(
        None, text, f"https://example.com/{text}"
    )


def _log(text: str) -> Callable[[C2paScannerApp, Pilot[None]], object]:
    return lambda app, _: app.post_message(LogMessage.info(text))


def _header(text: str) -> Callable[[C2paScannerApp, Pilot[None]], object]:
    def action(app: C2paScannerApp, _: Pilot[None]) -> None:
        app._sitemap = f"https://example.com/{text}"
        app._update_stats()

    return action


def _details(text: str) -> Callable[[C2paScannerApp, Pilot[None]], object]:
    return lambda app, _: app.push_screen(C2paDetailsScreen(text, f'{{"a": "{text}"}}'))


def _history(text: str) -> Callable[[C2paScannerApp, Pilot[None]], object]:
    return lambda app, _: app.push_screen(HistoryScreen([HistoryEntry(text, "heute", 1, 1, 0)]))


def _proxy(text: str) -> Callable[[C2paScannerApp, Pilot[None]], object]:
    return lambda app, _: app.push_screen(ProxyWarningScreen(ProxyDetection(text, "")))


def _scan_error(text: str) -> Callable[[C2paScannerApp, Pilot[None]], object]:
    """Ein Fehlertext des Servers landet im Log und als Meldung."""

    async def action(app: C2paScannerApp, pilot: Pilot[None]) -> None:
        async def fail(*args: object, **kwargs: object) -> None:
            raise ValueError(text)

        async def no_gateway(sitemap: str) -> bool:
            return False

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr("c2pa_scanner.app.SitemapScanService.scan", fail)
            patch.setattr(app, "_proxy_gateway_detected", no_gateway)
            app._run_scan("https://example.com/sitemap.xml")
            await app.workers.wait_for_complete()
            await pilot.pause()

    return action


_PLACES = [_table, _preview, _log, _header, _details, _history, _proxy, _scan_error]


@pytest.mark.parametrize("place", _PLACES)
class TestTui:
    def test_markup_stays_text(
        self, place: Callable[[str], Callable[[C2paScannerApp, Pilot[None]], object]]
    ) -> None:
        text, clicks = _show(place(_CLICK))
        assert not [click for click in clicks if "open_link" not in click]
        assert "[@click=app.bell]Klick" in text

    def test_control_characters_are_removed(
        self, place: Callable[[str], Callable[[C2paScannerApp, Pilot[None]], object]]
    ) -> None:
        text, _ = _show(place(_ESCAPES))
        assert not _CONTROL.search(text.replace("\n", ""))
        assert "a]0;xbcd" in text


class TestLinks:
    @pytest.mark.parametrize(
        "text", ["[/]", "\\[/]", "a\\", "\\\\", "[b]x", "x[@click=app.bell]y[/]", "[[a]", "]["]
    )
    def test_label_is_shown_literally(self, text: str) -> None:
        app = C2paScannerApp()
        content = Content.from_markup(app.link_markup(text, "https://example.com/"))
        assert content.plain.rstrip() == text
        assert len(content.spans) == 1

    @pytest.mark.parametrize(
        "target", ["file:///C:/x.exe", "\\\\host\\share\\x.exe", "C:\\x.exe", "https://", "x:y"]
    )
    def test_only_web_addresses_are_clickable(
        self, target: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        opened: list[str] = []
        monkeypatch.setattr(os, "startfile", opened.append, raising=False)
        monkeypatch.setattr("subprocess.Popen", lambda args: opened.append(args[-1]))
        monkeypatch.setattr(webbrowser, "open", opened.append)
        app = C2paScannerApp()
        content = Content.from_markup(app.link_markup("Ziel", target))
        app.action_open_link("1")
        assert content.plain == "Ziel"
        assert not content.spans
        assert opened == []


def test_cli_prints_no_control_characters(capsys: pytest.CaptureFixture[str]) -> None:
    finding = ImageFinding(
        f"https://example.com/{_ESCAPES}\n.jpg",
        "https://example.com/",
        True,
        f"http://x/{_ESCAPES}",
        Verdict.C2PA_OTHER,
    )
    _print_findings([finding], 1)
    out = capsys.readouterr().out
    assert not _CONTROL.search(out.replace("\n", ""))
    assert len(out.splitlines()) == 5


def test_cli_scan_log_prints_no_control_characters(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from c2pa_scanner.__main__ import _cmd_scan, build_parser

    async def scan(self: object, source: str, **kwargs: Callable[[str], None]) -> None:
        kwargs["on_log"](_ESCAPES)
        raise ValueError(_ESCAPES)

    monkeypatch.setattr("c2pa_scanner.services.sitemap_scan.SitemapScanService.scan", scan)
    args = build_parser().parse_args(["scan", "x.xml", "--accept-disclaimer"])
    assert _cmd_scan(args) == 1
    err = capsys.readouterr().err
    assert err.count("a]0;xbcd") == 2
    assert not _CONTROL.search(err.replace("\n", ""))
