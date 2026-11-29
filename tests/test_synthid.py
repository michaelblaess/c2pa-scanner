"""Übergabe an den SynthID Detector: Dateiname, Speichern, Browser."""

from __future__ import annotations

import asyncio
import io
import webbrowser
from pathlib import Path

import pytest
from PIL import Image
from textual.widgets import Input
from textual_fspicker import FileSave

from c2pa_scanner.app import C2paScannerApp
from c2pa_scanner.domain.models import ImageFinding, Verdict
from c2pa_scanner.services.synthid import SYNTHID_DETECTOR_URL, is_image, suggested_filename

_URL = "https://example.com/media/foto.jpg?sfvrsn=1"


def _image(fmt: str) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (4, 4), "red").save(buffer, fmt)
    return buffer.getvalue()


@pytest.mark.parametrize(
    ("url", "fmt", "expected"),
    [
        (_URL, "JPEG", "foto.jpg"),
        ("https://example.com/a/foto.JPEG", "JPEG", "foto.jpeg"),
        ("https://example.com/a/foto.jpg", "WEBP", "foto.webp"),
        ("https://example.com/media/4711", "PNG", "4711.png"),
        ("https://example.com/media/v1.2", "PNG", "v1.2.png"),
        ("https://example.com/a%3Ab.png", "PNG", "a_b.png"),
        ("https://example.com/", "PNG", "bild.png"),
    ],
)
def test_filename_matches_the_content(url: str, fmt: str, expected: str) -> None:
    assert suggested_filename(url, _image(fmt)) == expected


def test_path_traversal_stays_a_plain_name() -> None:
    name = suggested_filename("https://example.com/..%5C..%2Fevil.png", _image("PNG"))
    assert "/" not in name
    assert "\\" not in name


@pytest.mark.parametrize("fmt", ["JPEG", "PNG", "WEBP", "AVIF", "GIF", "TIFF", "BMP"])
def test_scanned_formats_count_as_image(fmt: str) -> None:
    """Jedes Format, das der Scanner einsammelt, muss sich auch übergeben lassen."""
    assert is_image(_image(fmt))


def test_error_page_is_not_an_image() -> None:
    assert not is_image(b"<!doctype html><title>Login</title>")


def _run(
    monkeypatch: pytest.MonkeyPatch, data: bytes, target: Path | None, opens: bool = True
) -> tuple[list[str], bool, list[str]]:
    """Wählt den Menüeintrag und bestätigt oder verwirft den Speichern-Dialog."""
    opened: list[str] = []
    messages: list[str] = []

    def fake_open(url: str) -> bool:
        opened.append(url)
        return opens

    monkeypatch.setattr(webbrowser, "open", fake_open)

    async def scenario() -> bool:
        app = C2paScannerApp()
        monkeypatch.setattr(app, "_ask_disclaimer", lambda: None)
        monkeypatch.setattr(app, "notify", lambda message, **kwargs: messages.append(str(message)))
        async with app.run_test(size=(160, 45)) as pilot:
            await pilot.pause()
            app._preview_cache[_URL] = data
            app._current_finding = ImageFinding(
                _URL, "https://example.com/", False, None, Verdict.NO_C2PA
            )
            app._on_context_menu("check_synthid")
            for _ in range(500):
                await pilot.pause(0.01)
                if messages or (isinstance(app.screen, FileSave) and app.screen.query(Input)):
                    break
            else:
                raise AssertionError(f"weder Dialog noch Meldung: {app.screen}")
            dialog = isinstance(app.screen, FileSave)
            if dialog:
                assert app.screen.query_one(Input).value == "foto.jpg"
                app.screen.dismiss(target)
                for _ in range(5):
                    await pilot.pause()
            return dialog

    dialog = asyncio.run(scenario())
    return opened, dialog, messages


def test_saves_image_and_opens_the_portal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data = _image("JPEG")
    target = tmp_path / "foto.jpg"
    opened, dialog, messages = _run(monkeypatch, data, target)
    assert dialog
    assert target.read_bytes() == data
    assert opened == [SYNTHID_DETECTOR_URL]
    assert any("foto.jpg" in m for m in messages)


def test_cancel_saves_and_opens_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    opened, dialog, messages = _run(monkeypatch, _image("JPEG"), None)
    assert dialog
    assert opened == []
    assert messages == []


def test_write_error_keeps_the_portal_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened, _, messages = _run(monkeypatch, _image("JPEG"), tmp_path / "fehlt" / "foto.jpg")
    assert opened == []
    assert len(messages) == 1


def test_missing_browser_names_the_address(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, _, messages = _run(monkeypatch, _image("JPEG"), tmp_path / "foto.jpg", opens=False)
    assert any(SYNTHID_DETECTOR_URL in m for m in messages)


def test_error_page_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    opened, dialog, messages = _run(monkeypatch, b"<html>Login</html>", None)
    assert not dialog
    assert opened == []
    assert messages == ["Das Bild konnte nicht geladen werden"]
