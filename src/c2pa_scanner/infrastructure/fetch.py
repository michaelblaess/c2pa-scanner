"""HTTP-Abruf mit Obergrenze fuer Groesse und Dauer.

Gezaehlt werden die ENTPACKTEN Bytes: eine kleine, stark komprimierte Antwort darf
den Arbeitsspeicher nicht fuellen. Das Timeout von httpx gilt nur je Netzoperation,
deshalb kommt eine Frist fuer den ganzen Abruf dazu.
"""

from __future__ import annotations

import asyncio

import httpx

from c2pa_scanner.i18n import t
from c2pa_scanner.infrastructure.tls import CertificateError, is_certificate_error

_MB = 1024 * 1024

# Das Sitemap-Protokoll erlaubt 50 MB, robots.txt wertet Google bis 500 KB aus.
SITEMAP_LIMIT = 64 * _MB
ROBOTS_LIMIT = 2 * _MB
PAGE_LIMIT = 32 * _MB
IMAGE_LIMIT = 64 * _MB

_MAX_SECONDS = 300.0


class ResponseTooLargeError(Exception):
    """Die Antwort ist groesser als erlaubt."""

    def __init__(self, limit: int) -> None:
        super().__init__(t("error.too_large", limit=limit // _MB))


async def fetch(
    client: httpx.AsyncClient, url: str, limit: int, *, truncate: bool = False
) -> httpx.Response:
    """Laedt eine Adresse per GET, hoechstens limit entpackte Bytes.

    Mit truncate wird eine zu grosse Antwort gekuerzt statt abgelehnt, siehe
    is_truncated().

    Raises:
        ResponseTooLargeError:
        Wenn die Antwort groesser ist und truncate nicht gesetzt ist.
        CertificateError:
        Wenn das Zertifikat der Gegenstelle abgelehnt wurde.
    """
    request = client.build_request("GET", url)
    try:
        async with asyncio.timeout(_MAX_SECONDS):
            return await _fetch(client, request, limit, truncate)
    except TimeoutError as exc:
        raise httpx.ReadTimeout(t("error.timeout"), request=request) from exc
    except httpx.ConnectError as exc:
        if is_certificate_error(exc):
            raise CertificateError from exc
        raise


def is_truncated(response: httpx.Response) -> bool:
    """True, wenn fetch() die Antwort gekuerzt hat."""
    return bool(response.extensions.get("truncated", False))


async def _fetch(
    client: httpx.AsyncClient, request: httpx.Request, limit: int, truncate: bool
) -> httpx.Response:
    # Weiterleitungen von Hand: httpx wuerde deren Inhalt sonst unbegrenzt einlesen.
    history: list[httpx.Response] = []
    while True:
        response = await client.send(request, stream=True, follow_redirects=False)
        try:
            if client.follow_redirects and response.next_request is not None:
                if len(history) >= client.max_redirects:
                    raise httpx.TooManyRedirects("Too many redirects", request=request)
                history.append(response)
                request = response.next_request
                continue
            body, truncated = await _read(response, limit, truncate)
        finally:
            await response.aclose()
        headers = response.headers.copy()
        for name in ("content-encoding", "content-length", "transfer-encoding"):
            if name in headers:
                del headers[name]
        return httpx.Response(
            response.status_code,
            headers=headers,
            content=body,
            request=response.request,
            history=history,
            extensions={"truncated": truncated},
        )


async def _read(response: httpx.Response, limit: int, truncate: bool) -> tuple[bytes, bool]:
    # Mehrfach gepackt kann schon ein einzelner Netzblock beliebig gross werden.
    if "," in response.headers.get("content-encoding", ""):
        raise httpx.DecodingError("Multiple content encodings", request=response.request)
    body = bytearray()
    async for chunk in response.aiter_bytes():
        body += chunk
        if len(body) > limit:
            if truncate:
                return bytes(body[:limit]), True
            raise ResponseTooLargeError(limit)
    return bytes(body), False
