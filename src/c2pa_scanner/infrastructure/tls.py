"""Zertifikatspruefung fuer httpx und Chromium.

httpx prueft gegen den Zertifikatsspeicher des Betriebssystems statt gegen eine
mitgelieferte Liste. Nur dort steht das Stammzertifikat eines Firmenproxys.
"""

from __future__ import annotations

import ssl
from functools import lru_cache

import truststore

from c2pa_scanner.i18n import t


class CertificateError(Exception):
    """Das Zertifikat der Gegenstelle wurde abgelehnt."""

    def __init__(self) -> None:
        super().__init__(f"{t('error.certificate')}. {t('error.certificate_hint')}")


@lru_cache(maxsize=1)
def _system_context() -> ssl.SSLContext:
    return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)


def httpx_verify(verify_tls: bool) -> ssl.SSLContext | bool:
    """Wert fuer den Parameter verify von httpx."""
    return _system_context() if verify_tls else False


def is_certificate_error(exc: BaseException) -> bool:
    """True, wenn ein Abruf per httpx oder Chromium am Zertifikat gescheitert ist."""
    cause: BaseException | None = exc
    while cause is not None:
        if isinstance(cause, ssl.SSLCertVerificationError):
            return True
        cause = cause.__cause__ or cause.__context__
    # Chromium: "Page.goto: net::ERR_CERT_... at <Adresse>". Die Adresse zaehlt nicht mit.
    return "net::ERR_CERT_" in str(exc).partition(" at ")[0]
