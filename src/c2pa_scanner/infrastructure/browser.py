"""Optionales Browser-Rendering (Playwright) fuer JS-gerenderte Bilder.

Die Regex-Extraktion aus web.py findet nur Bild-URLs, die im ausgelieferten
Server-HTML stehen. Baut eine Seite ihre Bilder erst clientseitig per JS ins
(Shadow-)DOM (z.B. lazy per fetch, JS-gesetzte background-images), fehlen diese.
Der PageRenderer laedt die Seite in einem echten Chromium (Playwright), wartet
auf das gerenderte DOM und sammelt die Bild-URLs - inkl. offener Shadow-Roots
und CSS-background-images. Rendering ist teuer und daher zuschaltbar.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import sys
from types import TracebackType
from typing import Any
from urllib.parse import urldefrag

from c2pa_scanner.i18n import t
from c2pa_scanner.infrastructure.consent import accept_consent
from c2pa_scanner.infrastructure.tls import CertificateError, is_certificate_error
from c2pa_scanner.infrastructure.urls import web_url

# page.evaluate und page.close haben in Playwright kein eigenes Zeitlimit.
_COLLECT_SECONDS = 30.0
_CLOSE_SECONDS = 10.0

# Woran eine gesperrte Sandbox zu erkennen ist: am Text von Playwright oder, falls der
# sich aendert, an dem von Chromium selbst.
_SANDBOX_MARKERS = ("Chromium sandboxing failed", "No usable sandbox")

# JS-Sammler: laeuft im Seitenkontext, geht das DOM inkl. offener Shadow-Roots
# durch und liefert alle <img>-Quellen sowie CSS-background-image-URLs.
_COLLECT_JS = r"""() => {
  const urls = new Set();
  const add = (u) => { if (u) urls.add(u); };
  const bgUrls = (value) => {
    if (!value || value === 'none') return;
    const re = /url\((['"]?)(.*?)\1\)/g;
    let m;
    while ((m = re.exec(value)) !== null) { add(m[2]); }
  };
  const walk = (root) => {
    const nodes = root.querySelectorAll('*');
    for (const el of nodes) {
      if (el.tagName === 'IMG') { add(el.currentSrc || el.src); }
      if (el.tagName === 'SOURCE' && el.srcset) {
        el.srcset.split(',').forEach((part) => add(part.trim().split(/\s+/)[0]));
      }
      try { bgUrls(getComputedStyle(el).backgroundImage); } catch (e) { /* ignore */ }
      if (el.shadowRoot) { walk(el.shadowRoot); }
    }
  };
  walk(document);
  return Array.from(urls);
}"""


def sandbox_enabled() -> bool:
    """Chromium-Sandbox an - nur als root unter Linux startet Chromium damit nicht."""
    if sys.platform.startswith("linux"):
        return os.geteuid() != 0
    return True


class SandboxBlockedError(Exception):
    """Das System laesst die Chromium-Sandbox nicht zu."""

    def __init__(self) -> None:
        super().__init__(t("error.sandbox"))


async def launch_chromium(
    playwright: Any, *, args: list[str], proxy: str = "", headless: bool = True
) -> Any:
    """Startet Chromium mit Sandbox.

    Raises:
        SandboxBlockedError:
        Wenn das System die Sandbox sperrt. Ohne Sandbox wird bewusst nicht gestartet.
    """
    try:
        return await playwright.chromium.launch(
            headless=headless,
            args=args,
            chromium_sandbox=sandbox_enabled(),
            proxy={"server": proxy} if proxy else None,
        )
    except Exception as exc:
        if any(marker in str(exc) for marker in _SANDBOX_MARKERS):
            raise SandboxBlockedError from exc
        raise


async def goto(page: Any, url: str, **options: Any) -> None:
    """Laedt eine Adresse und meldet ein abgelehntes Zertifikat als CertificateError."""
    try:
        await page.goto(url, **options)
    except Exception as exc:
        if is_certificate_error(exc):
            raise CertificateError from exc
        raise


async def close_page(page: Any) -> None:
    """Schliesst eine Seite, ohne auf ein blockierendes Seitenskript zu warten."""
    with contextlib.suppress(TimeoutError):
        async with asyncio.timeout(_CLOSE_SECONDS):
            await page.close()


class PageRenderer:
    """Rendert Seiten mit einem gemeinsam genutzten Chromium und liefert Bild-URLs.

    Als Async-Context-Manager verwenden: startet Playwright + Browser einmal,
    schliesst beide beim Verlassen.
    """

    def __init__(
        self,
        *,
        timeout: float,
        proxy: str = "",
        headless: bool = True,
        accept_consent: bool = True,
        verify_tls: bool = True,
    ) -> None:
        self._timeout = timeout
        self._proxy = proxy.strip()
        self._headless = headless
        self._accept_consent = accept_consent
        self._verify_tls = verify_tls
        self._pw: Any = None
        self._browser: Any = None

    async def __aenter__(self) -> PageRenderer:
        from playwright.async_api import async_playwright

        self._pw = await async_playwright().start()
        try:
            self._browser = await launch_chromium(
                self._pw,
                args=["--disable-dev-shm-usage"],
                proxy=self._proxy,
                headless=self._headless,
            )
        except BaseException:
            # __aexit__ laeuft nach einem Fehler hier nicht mehr.
            await self._pw.stop()
            raise
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._browser is not None:
            await self._browser.close()
        if self._pw is not None:
            await self._pw.stop()

    async def image_urls(self, page_url: str) -> list[str]:
        """Rendert page_url und liefert die absoluten, deduplizierten Bild-URLs."""
        if self._browser is None or web_url(page_url) is None:
            return []
        page = await self._browser.new_page(ignore_https_errors=not self._verify_tls)
        try:
            await goto(
                page, page_url, wait_until="networkidle", timeout=int(self._timeout * 1000)
            )
            # Hinter einem Consent-Banner bleiben Bilder haeufig ungeladen (die
            # Seite schaltet sie erst nach der Zustimmung frei) - erst zustimmen,
            # dann einsammeln.
            if self._accept_consent:
                await accept_consent(page)
            async with asyncio.timeout(_COLLECT_SECONDS):
                raw: list[str] = await page.evaluate(_COLLECT_JS)
        finally:
            await close_page(page)

        result: list[str] = []
        seen: set[str] = set()
        for candidate in raw:
            if not candidate or candidate.startswith("data:"):
                continue
            resolved = web_url(candidate, page_url)
            if resolved is None:
                continue
            absolute = urldefrag(resolved)[0]
            if absolute.lower().endswith(".svg"):
                continue
            if absolute not in seen:
                seen.add(absolute)
                result.append(absolute)
        return result
