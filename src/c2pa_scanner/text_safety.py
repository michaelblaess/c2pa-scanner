"""Fremdtext fuer Oberflaeche, Konsole und Export entschaerfen.

Adressen, Metadaten und Fehlertexte stammen von der gescannten Seite. Steuerzeichen
darin wuerde das Terminal ausfuehren, eckige Klammern wuerde Textual als Markup lesen.
"""

from __future__ import annotations

import re

from rich.text import Text

_LINE_BREAKS = re.compile(r"\r\n|[\t\n\r]")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_CONTROL_KEEP_LINES = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def clean(value: object, *, keep_lines: bool = False) -> str:
    """Entfernt alle Steuerzeichen (C0, DEL, C1).

    Tabulatoren und Zeilenumbrueche werden zu Leerzeichen, mit keep_lines bleiben
    Tabulator und Zeilenvorschub stehen.
    """
    text = str(value)
    if keep_lines:
        return _CONTROL_KEEP_LINES.sub("", text)
    return _CONTROL.sub("", _LINE_BREAKS.sub(" ", text))


def plain_text(value: object, *, no_wrap: bool = False) -> Text:
    """Fremdtext als Text-Objekt - Markup darin wird woertlich angezeigt."""
    return Text(clean(value), no_wrap=no_wrap, end="")
