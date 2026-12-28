"""Pruefung fremder Adressen aus Sitemap, robots.txt und HTML."""

from __future__ import annotations

import re
from urllib.parse import quote, urljoin, urlsplit

_IGNORED = re.compile(r"[\t\r\n]")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def web_url(raw: str, base: str = "") -> str | None:
    """Loest eine fremde Adresse auf und laesst nur http(s) mit Hostnamen durch.

    Lokale Pfade, UNC-Pfade und andere Schemata ergeben None, ebenso kaputte
    Adressen. Steuerzeichen werden wie im Browser kodiert.
    """
    try:
        absolute = urljoin(base, _IGNORED.sub("", raw.strip()))
        parts = urlsplit(absolute)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            return None
    except ValueError:
        return None
    return _CONTROL.sub(lambda match: quote(match.group()), absolute)
