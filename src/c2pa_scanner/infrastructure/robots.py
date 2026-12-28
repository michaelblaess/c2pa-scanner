"""robots.txt-Auswertung: prueft, ob eine Seite abgerufen werden darf.

Logik uebernommen aus dem sitemap-tracker (models/robots.py), mit einer
Abweichung: der httpx-Client wird injiziert statt selbst geoeffnet. Beide
Sitemap-Scanner haben bereits einen konfigurierten Client (Proxy, Timeout,
User-Agent) - ein zweiter wuerde die Proxy-Konfiguration duplizieren.

Ausgewertet wird nur der `User-agent: *`-Block; das Tool tritt nicht unter
einem eigenen Bot-Namen auf.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlparse, urlunparse

import httpx

from c2pa_scanner.i18n import t
from c2pa_scanner.infrastructure.fetch import ROBOTS_LIMIT, fetch, is_truncated


@dataclass(frozen=True)
class _PathPattern:
    """Pfadmuster, an den Sternchen zerlegt. Der Abgleich kommt ohne Regex und damit
    ohne Backtracking aus - Muster und Pfad stammen beide vom gescannten Server."""

    parts: tuple[str, ...]
    anchored_end: bool

    def matches(self, path: str) -> bool:
        first, *rest = self.parts
        if not path.startswith(first):
            return False
        position = len(first)
        if not rest:
            return not self.anchored_end or position == len(path)
        last = rest.pop() if self.anchored_end else ""
        for part in rest:
            found = path.find(part, position)
            if found < 0:
                return False
            position = found + len(part)
        return len(path) - len(last) >= position and path.endswith(last)


def _compile_pattern(pattern: str) -> _PathPattern:
    """Zerlegt ein robots-Pfadmuster fuer den Abgleich.

    Der Standard (RFC 9309) kennt zwei Sonderzeichen: `*` fuer eine beliebige
    Zeichenfolge und `$` am Ende fuer "Pfad endet hier". Ohne diese Behandlung
    greifen reale Regeln wie `Disallow: /*CR-Dokumentation.pdf$` nie, weil kein
    Pfad buchstaeblich mit `/*CR-` beginnt.

    Args:
        pattern:
        Pfadmuster aus einer Disallow-/Allow-Zeile.

    Returns:
        Muster, das am Pfadanfang ankert.
    """
    anchored_end = pattern.endswith("$")
    raw = pattern[:-1] if anchored_end else pattern
    return _PathPattern(tuple(raw.split("*")), anchored_end)


class RobotsChecker:
    """Laedt und parst die robots.txt einer Domain (Disallow/Allow)."""

    def __init__(self) -> None:
        # (Musterlaenge, kompiliertes Muster, erlaubt) - die Laenge entscheidet,
        # welche Regel bei mehreren Treffern gewinnt (spezifischste zuerst).
        self._rules: list[tuple[int, _PathPattern, bool]] = []
        self._loaded = False

    async def load(
        self,
        client: httpx.AsyncClient,
        base_url: str,
        on_log: Callable[[str], None] | None = None,
    ) -> None:
        """Laedt die robots.txt zur angegebenen URL.

        Nicht erreichbar oder kein 200 = keine Regeln = alles erlaubt. Das ist
        bewusst die freundliche Auslegung: ein fehlendes robots.txt ist keine
        Sperre.

        Args:
            client:
            Bereits konfigurierter httpx-Client (Proxy/Timeout/Header).
            base_url:
            Beliebige URL der Zieldomain; daraus wird /robots.txt abgeleitet.
            on_log:
            Bekommt eine Meldung, wenn die Datei zu gross ist und gekuerzt wurde.
        """
        parsed = urlparse(base_url)
        robots_url = urlunparse((parsed.scheme, parsed.netloc, "/robots.txt", "", "", ""))
        try:
            response = await fetch(client, robots_url, ROBOTS_LIMIT, truncate=True)
            if response.status_code == 200:
                text = response.text
                if is_truncated(response):
                    # Die letzte Zeile ist angeschnitten und waere eine falsche Regel.
                    text = text.rpartition("\n")[0]
                    if on_log is not None:
                        on_log(t("log.robots_truncated", limit=ROBOTS_LIMIT // (1024 * 1024)))
                self._parse(text)
        except Exception:  # noqa: BLE001 - robots.txt ist optional
            pass
        self._loaded = True

    def _parse(self, text: str) -> None:
        """Parst Disallow/Allow aus dem `User-agent: *`-Block."""
        in_wildcard_block = False

        for raw_line in text.splitlines():
            line = raw_line.strip()
            if "#" in line:
                line = line[: line.index("#")].strip()
            if not line:
                continue

            lower = line.lower()
            if lower.startswith("user-agent:"):
                in_wildcard_block = line[len("user-agent:") :].strip() == "*"
                continue
            if not in_wildcard_block:
                continue

            if lower.startswith("disallow:"):
                path = line[len("disallow:") :].strip()
                if path:  # "Disallow:" ohne Pfad heisst: alles erlaubt
                    self._rules.append((len(path), _compile_pattern(path), False))
            elif lower.startswith("allow:"):
                path = line[len("allow:") :].strip()
                if path:
                    self._rules.append((len(path), _compile_pattern(path), True))

    def is_allowed(self, url: str) -> bool:
        """Prueft, ob die URL abgerufen werden darf.

        Bei mehreren passenden Regeln gewinnt die laengste (spezifischste); bei
        gleicher Laenge gewinnt Allow - so schreibt es RFC 9309 vor.
        """
        if not self._rules:
            return True

        parsed = urlparse(url)
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        best_length = -1
        allowed = True
        for length, pattern, rule_allows in self._rules:
            if not pattern.matches(path):
                continue
            if length > best_length or (length == best_length and rule_allows):
                best_length = length
                allowed = rule_allows
        return allowed

    @property
    def is_loaded(self) -> bool:
        """Gibt zurueck, ob ein Ladeversuch stattgefunden hat."""
        return self._loaded
